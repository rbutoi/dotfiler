# coding: utf-8
from __future__ import absolute_import

import os
import re
import subprocess
import sys

from itertools import groupby
from .real_filesystem import RealFS
from .virtual_fs import VirtualFS
from .logging import (log_mkdir, log_link, log_verbose,
                      log_error, log_rm)


class File(object):
    def __init__(self, name, envs):
        self.name = name
        # Sorted so the 'exists in more then one environments' message is
        # reproducible. Dir used to use list(set(...)) — arbitrary order — and
        # File did not dedupe at all. Only ever read for that message and for a
        # len() check, so the specific order is cosmetic; determinism is not.
        self.envs = sorted(set(envs))

    def __repr__(self):
        return 'File: ({0})/{1}'.format(
            '|'.join(self.envs),
            self.name)

    def __eq__(self, right):
        return (isinstance(right, File) and
                self.name == right.name and
                self.envs == right.envs)


class Dir(object):
    def __init__(self, name, envs, children=None):
        self.name = name
        self.envs = sorted(set(envs))       # see File.__init__
        self.children = list(children) if children else []

    def __repr__(self):
        # list() because children used to be a py3 filter object, which repr()
        # would consume: printing a tree silently emptied it.
        return 'Dir: ({0})/{1}/[{2}]'.format(
            '|'.join(self.envs),
            self.name,
            ', '.join(repr(child) for child in list(self.children)))

    def __eq__(self, right):
        return (isinstance(right, Dir) and
                self.name == right.name and
                self.envs == right.envs and
                self.children == right.children)


def processor_real(actions, created_links, fs):
    new_created_links = created_links.copy()

    def mkdir(dir):
        fs.mkdir(dir)
        log_mkdir('Directory {0} was created.'.format(dir))

    def rm(dir):
        fs.rm(dir)
        new_created_links.pop(dir, None)
        log_rm('Symlink {0} was removed.'.format(dir))

    def link(source, target):
        fs.symlink(source, target)
        new_created_links[target] = source
        log_link('Symlink from {0} to {1} was created'.format(
            target, source))

    def already_linked(source, target):
        # Record it. This used to only log, so a link that existed but was
        # missing from the ledger could never get into it — the ledger
        # structurally under-reported, and those links then became invisible to
        # the dangling-link cleanup.
        new_created_links[target] = source
        log_verbose('Symlink from {0} to {1} already exists'.format(
            target, source))

    def error(message):
        log_error(message)

    mapping = locals()
    for action in actions:
        mapping[action[0].replace('-', '_')](*action[1:])

    return new_created_links


def processor_dry(actions, created_links, fs):
    mapping = {'mkdir': (log_mkdir, 'Directory {0} will be created'),
               'link': (log_link, 'Symlink from  {1} to {0} will be created'),
               'already-linked': (
                   log_verbose, 'Symlink from {1} to {0} already exists'),
               'error': (log_error, '{0}'),
               'rm': (log_rm, 'Symlink {0} will be removed.')}
    for action in actions:
        func, fmt = mapping[action[0]]
        func(fmt.format(*action[1:]))

    return created_links


def create_tree_from_entries(entries):
    """Build the file tree from (relpath_tuple, env_label) pairs.

    Sorting by the relpath alone — deliberately excluding the env label — is
    what makes groupby() below see the same relative path from two different
    environments as one adjacent group. That is the conflict detector, so do
    not "improve" the sort key to include the label.

    Tuples rather than the old newline+os.sep joined string: that round-trip
    was lossy (a filename containing a newline corrupted the tree) and existed
    only to serve the text-based test helper, which now goes through
    create_tree_from_text().
    """
    return _build_tree(sorted(entries, key=lambda entry: entry[0]))


def _build_tree(entries):
    # Drop entries with nothing left to consume. The test is on the first
    # *component*, not on the tuple: a path ending in os.sep yields a trailing
    # empty component, and it is hitting that empty component which terminates
    # the recursion and leaves an empty directory as a childless Dir. Using a
    # plain `if not entries` here instead would turn it into a File('').
    entries = [entry for entry in entries if entry[0] and entry[0][0]]
    if not entries:
        return []

    result = []
    for name, group in groupby(entries, key=lambda entry: entry[0][0]):
        group = list(group)
        labels = [label for _, label in group]
        # `len(rel) > 1` is equivalent to the original's "tail is a non-empty
        # list", which counts a lone trailing empty component as remaining
        # work — hence the childless-Dir case above.
        remainder = [(rel[1:], label) for rel, label in group if len(rel) > 1]
        result.append(Dir(name, labels, children=_build_tree(remainder))
                      if remainder
                      else File(name, labels))
    return result


def create_tree_from_text(text):
    """Build a tree from a newline-separated "env_label<sep>relative/path" list.

    Test helper. Production builds trees from the filesystem instead, via
    create_tree_from_filesystem().
    """
    entries = []
    for line in text.split('\n'):
        line = line.strip()
        if not line:
            continue
        parts = line.split(os.sep)
        entries.append((tuple(parts[1:]), parts[0]))
    return create_tree_from_entries(entries)


def create_tree_from_filesystem(base_dir, envs):
    ignored_dirs = {'.git'}
    # read ignored files from file.
    ignored_files_config = os.path.join(base_dir, '.dotignore')
    ignored_files = []

    if os.path.isfile(ignored_files_config):
        with open(ignored_files_config) as f:
            for line in f:
                file_name = line.rstrip()
                # we only add non empty files and ignore comments starting with #
                if file_name and not file_name.startswith('#'):
                    ignored_files.append(file_name)

    ignored_files = '(' + "|".join(ignored_files) + ')$' #format for regex
    ignored_files_re = re.compile(ignored_files, re.I)

    base_dir_len = len(base_dir)
    text = u''
    for env in envs:
        env_path = os.path.join(base_dir, env)

        for root, dirs, files in os.walk(env_path):
            dirs[:] = [d for d in dirs if d not in ignored_dirs]
            files[:] = [f for f in files if ignored_files_re.match(f) is None]

            for filename in files:
                full_path = os.path.join(root, filename)
                text += full_path[base_dir_len + 1:]
                text += u'\n'

    return create_tree_from_text(text)


def _within(path, root):
    """True if path is root itself, or lies underneath it.

    Deliberately not a bare prefix test: startswith('/x/.dots') also claims
    '/x/.dots-backup/y', which would make us adopt and rewrite a symlink we do
    not own.
    """
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _resolve_link(link_path, raw_target):
    """The absolute, normalized value of a symlink.

    os.readlink can return a relative path. Every ownership test compares
    against absolute environment roots, so a relative value has to be resolved
    against the link's own directory first or it is silently judged foreign.
    """
    if raw_target is None:
        return None
    if not os.path.isabs(raw_target):
        raw_target = os.path.join(os.path.dirname(link_path), raw_target)
    return os.path.normpath(raw_target)


def _owner(roots, path):
    """The first root that contains path, or None if no root does."""
    if path is None:
        return None
    for root in roots:
        if _within(path, root):
            return root
    return None


def create_install_actions(base_dir, home_dir, tree, filesystem):
    actions = []
    vfs = VirtualFS(filesystem)
    # The set of trees we consider ours, and so may rewrite. Replaced with the
    # configured environment roots once environments can live anywhere; while
    # they are pinned under base_dir there is exactly one.
    roots = [base_dir]

    def push_action(action, *args):
        action = (action,) + args

        # each destructive action is applied to the
        # virtual filesystem to get actual view
        if action[0] in ('rm', 'mkdir', 'link'):
            getattr(vfs, action[0])(*action[1:])

        if len(list(filter(lambda a: a == action, actions))) == 0:
            actions.append(action)

    def push_actions(actions):
        for action in actions:
            push_action(*action)

    def walk(items, prefix=tuple()):
        """Returns tuples (path, env, alternatives) to where path is a
        path to a leaf item of the file tree or a
        directory with files from one env only.
        Alternatives, is the structure and could be tried in case
        when initial path already exists."""

        for item in items:
            new_prefix = prefix + (item.name,)
            children = getattr(item, 'children', [])

            if len(item.envs) > 1:
                if children:
                    for result in walk(children, prefix=new_prefix):
                        yield result
                else:
                    yield (prefix + (item.name,),
                           item.envs,
                           [])
            else:
                yield (new_prefix,
                       item.envs,
                       walk(children, prefix=new_prefix))

    def process(path, envs, alternatives):
        if len(envs) > 1:
            push_action('error', 'File {0} exists in more then one environments: {1}'.format(
                os.path.join(*path), ', '.join(envs)))
            return

        source = os.path.join(base_dir, envs[0], *path)
        target = os.path.join(home_dir, *path)

        exists = vfs.exists(target)
        is_symlink = exists and vfs.is_symlink(target)

        target_dir = os.path.dirname(target)
        # This one genuinely wants the whole chain resolved.
        in_symlinked_directory = vfs.realpath(target_dir) != target_dir

        raw_target = vfs.get_symlink_target(target) if is_symlink else None
        link_target = _resolve_link(target, raw_target) if is_symlink else None

        # Compare the link's own single-level value against the exact string we
        # would write. The old test was `vfs.realpath(target) == source`, which
        # resolves the entire chain: for a link onto an intra-repo symlink (a
        # repo's CLAUDE.md -> AGENTS.md) realpath lands on AGENTS.md while
        # source is CLAUDE.md, so nothing matched, no branch fired, and the file
        # was silently unmanaged — invisible even to --dry.
        already_linked = is_symlink and link_target == source

        owner = _owner(roots, link_target)
        symlink_outside_envs = is_symlink and owner is None
        symlink_to_some_other_dotfile = (is_symlink and owner is not None
                                         and link_target != source)

        if already_linked and not in_symlinked_directory:
            push_action('already-linked', source, target)

        elif symlink_outside_envs:
            push_action('error', 'File {0} is a symlink to {1}, please, remove it manually if you really want to replace it.'.format(
                target, raw_target))

        elif not exists or symlink_to_some_other_dotfile or in_symlinked_directory:
            # now, add actions to create all intermediate directories
            # but only if there isn't such actions already
            mkdirs = []
            for i in range(1, len(path)):
                dirname = os.path.join(home_dir, *path[:-i])

                if vfs.exists(dirname):
                    if vfs.is_symlink(dirname):
                        raw_dir_target = vfs.get_symlink_target(dirname)
                        dir_target = _resolve_link(dirname, raw_dir_target)
                        if _owner(roots, dir_target) is not None:
                            push_action('rm', dirname)
                            push_action('mkdir', dirname)
                        else:
                            push_action('error', 'Intermediate directory {0} is a symlink to {1}, please remove it manually.'.format(
                                dirname, raw_dir_target))
                            break
                else:
                    action = ('mkdir', dirname)
                    if action not in actions:
                        mkdirs.insert(0, action)

            if not actions or actions[-1][0] != 'error':
                push_actions(mkdirs)

                if symlink_to_some_other_dotfile:
                    push_action('rm', target)

                push_action('link', source, target)

        elif exists and not is_symlink:
            # A real file is in the way. Try linking a parent directory instead
            # (the ~/Library case), else report it.
            alternatives = list(alternatives)
            if alternatives:
                for params in alternatives:
                    process(*params)
            else:
                push_action('error', 'File {0} already exists, can\'t make symlink instead of it.'.format(target))

    for item in walk(tree):
        process(*item)
    return actions


def create_actions_to_remove_broken_symlinks(created_links, fs):
    """Removes dangling symlinks, created during previous 'dot update' calls.
    This could happen when you remove or rename some file in the environment.
    """
    results = []

    for source, target in created_links.items():
        if fs.exists(source) \
           and fs.is_symlink(source) \
           and fs.realpath(source) == target \
           and not fs.exists(target):
            results.append(('rm', source))

    return results


def _get_envs(base_dir):
    """Searches installed environments in the base_dir.
    """
    ignored_dirs = ['.git', 'bin']
    envs = os.listdir(base_dir)
    envs = [env
            for env in envs
            if os.path.isdir(os.path.join(base_dir, env)) and env not in ignored_dirs]
    return envs


def _current_env_has_remote_upstream():
    """Returns True, if repository at CWD has at least one
    remote upstream."""
    if os.path.exists('.git'):
        process = subprocess.Popen(['git', 'remote'],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   encoding='utf-8')
        stdout = process.stdout.read()
        return bool(stdout)
    return False


def make_pull(base_dir, env):
    pwd = os.getcwd()
    try:
        os.chdir(os.path.join(base_dir, env))
        if _current_env_has_remote_upstream():
            log_verbose('Making pull in "{0}":'.format(env))
            process = subprocess.Popen(['git', 'pull'],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   encoding='utf-8')
            for line in process.stdout:
                log_verbose(' ' * 4 + line.strip())
    finally:
        os.chdir(pwd)


def update(base_dir, home_dir, args,
            processor=None,
            tree_builder=None):
    dry_run = args['--dry']
    envs = _get_envs(base_dir)

    if not args['--skip-pull']:
        for env in envs:
            make_pull(base_dir, env)

    # create a files tree
    if tree_builder is None:
        tree_builder = create_tree_from_filesystem
    tree = tree_builder(base_dir, envs)

    fs = RealFS()

    # now, generate 'rm' actions for broken symlinks, among created
    # during previous 'dot update' invocation
    created_links_filename = os.path.join(base_dir, '.created-links')
    if os.path.exists(created_links_filename):
        with open(created_links_filename) as f:
            created_links = dict((line.strip().split(' -> '))
                                 for line in f.readlines())
            remove_actions = create_actions_to_remove_broken_symlinks(created_links, fs)
    else:
        created_links = {}
        remove_actions = []

    # next, generate actions to create necessary symlinks
    actions = create_install_actions(base_dir, home_dir, tree, fs)

    if processor is None:
        processor = processor_dry if dry_run else processor_real

    created_links = processor(remove_actions + actions, created_links, fs)

    if not dry_run:
        with open(created_links_filename, 'w') as f:
            f.writelines('{0} -> {1}\n'.format(*item)
                         for item in sorted(created_links.items()))


def status(base_dir, home_dir, args):
    envs = _get_envs(base_dir)

    cwd = os.getcwd()

    try:
        for env in envs:
            full_path = os.path.join(base_dir, env)
            os.chdir(full_path)

            if os.path.exists('.git'):
                lines = []

                # check if it has remotes first, because if dont, than it is bad!
                if not _current_env_has_remote_upstream():
                    lines.append('This repository has no remote upstream.')

                # next check repository's status
                process = subprocess.Popen(['git', 'status', '--porcelain', '--branch'],
                                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                           encoding='utf-8')
                stdout = process.stdout.read()
                if stdout:
                    def replace_ahead(line):
                        if line.startswith('##'):
                            match = re.match(r'^##.*\[ahead (.*?)\].*$', line)
                            if match:
                                return 'Has {0} not pushed change(s).'.format(match.group(1))
                        else:
                            return line

                    new_lines = [line for line in stdout.split('\n')]
                    new_lines = map(replace_ahead, new_lines)
                    new_lines = filter(None, new_lines)
                    lines.extend(new_lines)

                # and finally, print all findings
                if lines:
                    print(env)
                    print('\n'.join('  ' + line for line in lines))
            else:
                print(env)
                print('  Is not version controlled.')

    finally:
        os.chdir(cwd)


def _normalize_url(url):
    """Returns tuple (real_url, env_name), using
    following rules:
    - if url has scheme, its returned as is.
    - if url is in the form username/repo, then
      we consider they are username/repo at the github
      and return full https url.
    - env_name is a last part of the path with removed
      '.git' suffix and 'dot[^-]*-' prefix.
    """

    # extract name
    name = url.rsplit('/', 1)[-1]
    name = re.sub(r'^dot[^-]*-', '', name)
    name = re.sub(r'\.git$', '', name)

    # check if this is a github shortcut
    match = re.match('^([^/:]+)/([^/]+)$', url)
    if match is not None:
        url = 'https://github.com/' + url
    return (url, name)


def _add_url(url):
    """Installs repo from given url at current dir.
    """
    url, env = _normalize_url(url)

    if os.path.exists(env):
        log_error('Environment "{0}" already exists.'.format(env))
    else:
        log_verbose('Cloning repository "{0} to "{1}" dir.'.format(url, env))
        process = subprocess.check_call(['git', 'clone', url, env])


def add(base_dir, home_dir, args):
    urls = args['<url>']

    original_cwd = os.getcwd()
    os.chdir(base_dir)

    try:
        for url in urls:
            _add_url(url)
    finally:
        os.chdir(original_cwd)


COMMANDS = dict(update=update,
                status=status,
                add=add)
