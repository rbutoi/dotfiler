# coding: utf-8
from __future__ import absolute_import

import ast
import os
import re
import subprocess
import sys

try:
    import tomllib
except ImportError:
    tomllib = None

from itertools import groupby
from .real_filesystem import RealFS
from .virtual_fs import VirtualFS
from .logging import (log_mkdir, log_link, log_verbose,
                      log_error, log_rm)


# Where dotfiler itself is installed. Set by bin/dot, and refused as an
# environment root: its bin/ would be linked over ~/bin.
TOOL_ROOT = None

# Patterns never linked out of any environment. These are the contents of the
# .dotignore that upstream shipped in base_dir, now built in so that an
# environment needs no configuration to behave sensibly. '.dotignore' is here so
# that an environment's own ignore file is never itself linked.
DEFAULT_IGNORE = (
    'readme.*',
    'news',
    'licence',
    'license',
    'changelog.*',
    '.gitignore',
    'tags',
    '.gitmodules',
    r'.*\.sw.',
    '.gitattributes',
    r'\.dotignore',
    # Python's bytecode cache appears beside any script that gets imported (a
    # test run is enough) and is never a dotfile.
    '__pycache__',
)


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


def _compile_ignore(patterns):
    """Compile ignore patterns the way dotfiler always has.

    Each pattern is an implicitly fully-anchored, case-insensitive regex tested
    against a *basename*: re.match anchors the start, the ')$' anchors the end.
    They are regexes and not globs, so '.gitignore' also matches 'agitignore'.
    Both quirks are kept deliberately — "fixing" either would change which
    files the long-standing default patterns match.

    No patterns compiles to '()$', which matches only the empty string, i.e.
    ignores nothing. That is the historical behaviour when the file is absent.
    """
    return re.compile('(' + '|'.join(patterns) + ')$', re.I)


def _read_ignore_file(path):
    """Patterns from a .dotignore-style file: one per line, '#' comments.

    Note rstrip() only, matching the original: a *leading* space is part of the
    pattern and will silently never match.
    """
    patterns = []
    if os.path.isfile(path):
        with open(path) as f:
            for line in f:
                line = line.rstrip()
                if line and not line.startswith('#'):
                    patterns.append(line)
    return patterns


class Env(object):
    """One dotfiles repository, rooted at an arbitrary absolute path.

    `label` is an opaque short name, not a path fragment. It is what travels
    through the file tree as the first component of each entry, so it must not
    contain a path separator.
    """

    def __init__(self, root, label=None, ignore_patterns=DEFAULT_IGNORE,
                 configured_root=None, source=None):
        self.root = os.path.normpath(root).rstrip(os.sep) or os.sep
        self.configured_root = configured_root or root
        self.label = label or os.path.basename(self.root)
        self.source = source            # config file this came from, for errors
        self.ignore_patterns = list(ignore_patterns)
        # A leading '/' anchors a pattern at the environment root, so it is
        # tested against the root-relative path ('a/b/name') instead of every
        # basename. Without it there is no way to drop a root-level file
        # without also dropping its namesakes deeper down: ignoring a repo's own
        # CLAUDE.md also dropped .claude/CLAUDE.md, the agent's user-level
        # instructions, which must be linked.
        self.ignore_re = _compile_ignore(
            [p for p in self.ignore_patterns if not p.startswith('/')])
        self.ignore_path_re = _compile_ignore(
            [p[1:] for p in self.ignore_patterns if p.startswith('/')])

        if os.sep in self.label:
            raise ValueError(
                'Environment label {0!r} must not contain {1!r}'.format(
                    self.label, os.sep))

    def ignores_rel(self, rel):
        """True if the file or directory at this root-relative path is ignored.

        Only the entry itself is tested, not the directories above it; `ignores`
        and the walk in create_tree_from_filesystem take care of those.
        """
        parts = rel.split(os.sep)
        return (self.ignore_re.match(parts[-1]) is not None
                or self.ignore_path_re.match('/'.join(parts)) is not None)

    def ignores(self, path):
        """True if path, or any directory above it within the root, is ignored.

        A pattern names a file or a directory, and a directory takes everything
        under it along, so a default like 'tags' also drops a directory of that
        name at any depth.
        """
        parts = os.path.relpath(path, self.root).split(os.sep)
        return any(self.ignores_rel(os.sep.join(parts[:i + 1]))
                   for i in range(len(parts)))

    def __repr__(self):
        return 'Env: {0} -> {1}'.format(self.label, self.root)


class EnvSet(object):
    """The environments to link from, in the order they were configured."""

    def __init__(self, envs):
        self.envs = list(envs)
        self._by_label = {}
        for env in self.envs:
            if env.label in self._by_label:
                other = self._by_label[env.label]
                raise ValueError(
                    'Two environments share the label {0!r}: {1} and {2}. '
                    'Give one of them an explicit, different label.'.format(
                        env.label, other.root, env.root))
            self._by_label[env.label] = env

    def __iter__(self):
        return iter(self.envs)

    def __len__(self):
        return len(self.envs)

    def __repr__(self):
        return 'EnvSet: [{0}]'.format(', '.join(repr(e) for e in self.envs))

    @property
    def roots(self):
        return [env.root for env in self.envs]

    def root_for(self, label):
        return self._by_label[label].root

    def owns(self, path):
        """The most specific environment containing path, or None."""
        if path is None:
            return None
        matches = [env for env in self.envs if _within(path, env.root)]
        return max(matches, key=lambda env: len(env.root)) if matches else None

    @classmethod
    def from_specs(cls, specs, global_patterns=DEFAULT_IGNORE):
        """Build from (configured_path, label_or_None, source_or_None) triples.

        Roots are expanded and realpath'd here, before anything compares them:
        source paths are built by string-joining a root, so a root containing an
        unresolved symlink component would never equal a resolved link value and
        every run would churn.
        """
        envs = []
        for spec in specs:
            configured, label, source = spec
            expanded = os.path.expanduser(os.path.expandvars(configured))
            if not os.path.isabs(expanded):
                raise ValueError(
                    'Environment path must be absolute, got {0!r}{1}'.format(
                        configured, ' (from {0})'.format(source) if source else ''))
            root = os.path.realpath(expanded)
            if not os.path.isdir(root):
                raise ValueError(
                    'Environment path {0!r} is not a directory{1}'.format(
                        configured, ' (from {0})'.format(source) if source else ''))
            if TOOL_ROOT and _within(root, os.path.realpath(TOOL_ROOT)):
                raise ValueError(
                    'Refusing to treat dotfiler\'s own directory {0} as an '
                    'environment: it would link its bin/ over your ~/bin.'.format(root))
            # The environment's own .dotignore, merged after the global
            # patterns. This is the point of the whole exercise: a repository
            # can say "never link this" in a file it owns, instead of in one
            # belonging to this tool.
            patterns = list(global_patterns) + _read_ignore_file(
                os.path.join(root, '.dotignore'))
            envs.append(Env(root, label=label, ignore_patterns=patterns,
                            configured_root=configured, source=source))
        return cls(envs)

    @classmethod
    def legacy(cls, base_dir, labels, ignore_patterns=None):
        """Environments as direct subdirectories of base_dir.

        The historical layout, kept so --base-dir keeps working and so the tests
        can express the old expectations unchanged. Roots are *not* realpath'd:
        the tests use synthetic paths, and this path is deprecated anyway.
        """
        if ignore_patterns is None:
            ignore_patterns = _read_ignore_file(os.path.join(base_dir, '.dotignore'))
        return cls([Env(os.path.join(base_dir, label), label=label,
                        ignore_patterns=ignore_patterns)
                    for label in labels])


def _config_files(config_dir):
    """config.toml, then conf.d/*.toml sorted. Same shape as mise and git."""
    files = []
    main = os.path.join(config_dir, 'config.toml')
    if os.path.isfile(main):
        files.append(main)
    conf_d = os.path.join(config_dir, 'conf.d')
    if os.path.isdir(conf_d):
        files.extend(sorted(os.path.join(conf_d, name)
                            for name in os.listdir(conf_d)
                            if name.endswith('.toml')))
    return files


def _strip_toml_comment(line):
    """Strip a '#' comment outside single- or double-quoted strings."""
    in_quote = None
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if in_quote == '"' and ch == '\\':
            escaped = True
        elif ch in ('"', "'"):
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
        elif ch == '#' and in_quote is None:
            return line[:idx].strip()
    return line.strip()


def _parse_toml_string(raw, path, lineno):
    if (len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"'):
        try:
            value = ast.literal_eval(raw)
        except (SyntaxError, ValueError) as exc:
            raise ValueError('{0}:{1}: invalid string {2!r}'.format(
                path, lineno, raw)) from exc
        if isinstance(value, str):
            return value
    if (len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'"):
        return raw[1:-1]
    raise ValueError('{0}:{1}: expected quoted string, got {2!r}'.format(
        path, lineno, raw))


def _load_toml_env_config(path):
    """Load config.toml/conf.d/*.toml, falling back from tomllib on Python < 3.11."""
    if tomllib is not None:
        with open(path, 'rb') as f:
            return tomllib.load(f)

    entries = []
    current = None
    with open(path, 'r', encoding='utf-8') as f:
        for lineno, raw_line in enumerate(f, 1):
            line = _strip_toml_comment(raw_line)
            if not line:
                continue
            if line == '[[env]]':
                current = {}
                entries.append(current)
                continue
            if line.startswith('['):
                raise ValueError('{0}:{1}: unsupported TOML section {2!r}'.format(
                    path, lineno, line))
            if current is None or '=' not in line:
                raise ValueError('{0}:{1}: unexpected TOML line {2!r}'.format(
                    path, lineno, line))
            key, raw_val = line.split('=', 1)
            key = key.strip()
            if not key:
                raise ValueError('{0}:{1}: empty TOML key'.format(path, lineno))
            current[key] = _parse_toml_string(raw_val.strip(), path, lineno)
    return {'env': entries}


def _read_config(config_dir):
    """Environment specs from the config directory, in file order."""
    specs = []
    for path in _config_files(config_dir):
        data = _load_toml_env_config(path)
        entries = data.get('env') or []
        if not isinstance(entries, list):
            raise ValueError('{0}: [[env]] must be a list of tables'.format(path))
        for entry in entries:
            if 'path' not in entry:
                raise ValueError('{0}: an [[env]] entry has no path'.format(path))
            specs.append((entry['path'], entry.get('label'), path))
    return specs


def default_config_dir():
    return (os.environ.get('DOTFILER_CONFIG_DIR')
            or os.path.join(os.path.expanduser('~'), '.config', 'dotfiler'))


def load_envset(args):
    """Resolve which environments to operate on.

    --env wins (bootstrap and escape hatch), then the config directory, then the
    deprecated --base-dir subdirectory scan.
    """
    config_dir = default_config_dir()
    # The machine's own ignore file applies however the environments are named.
    patterns = list(DEFAULT_IGNORE) + _read_ignore_file(
        os.path.join(config_dir, 'dotignore'))

    explicit = args.get('--env') or []
    if explicit:
        return EnvSet.from_specs([(path, None, '--env') for path in explicit],
                                 global_patterns=patterns)

    specs = _read_config(config_dir)
    if specs:
        return EnvSet.from_specs(specs, global_patterns=patterns)

    base_dir = args.get('--base-dir')
    if base_dir:
        log_error('warning: --base-dir is deprecated; declare environments in '
                  '{0}/config.toml instead.'.format(config_dir))
        return EnvSet.legacy(base_dir, discover_legacy_envs(base_dir))

    raise SystemExit(
        'No environments configured. Looked for {0}/config.toml and '
        '{0}/conf.d/*.toml.\nPass --env PATH (repeatable) to bootstrap, e.g.\n'
        '    dot update --env ~/dev/dotfiles --env ~/dev/private-dots'.format(
            config_dir))


def create_tree_from_filesystem(envset):
    ignored_dirs = {'.git'}
    entries = []

    for env in envset:
        for root, dirs, files in os.walk(env.root):
            here = os.path.relpath(root, env.root)

            def rel(name):
                return name if here == os.curdir else os.path.join(here, name)

            dirs[:] = [d for d in dirs
                       if d not in ignored_dirs and not env.ignores_rel(rel(d))]
            files[:] = [f for f in files if not env.ignores_rel(rel(f))]

            for filename in files:
                full_path = os.path.join(root, filename)
                relative = os.path.relpath(full_path, env.root)
                entries.append((tuple(relative.split(os.sep)), env.label))

    return create_tree_from_entries(entries)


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


def _resolve_parents(path):
    """Resolve symlinks in a path's ancestors, keeping its final component.

    realpath() on the whole path would follow the file itself, which breaks
    comparisons against a source that is deliberately an intra-repo symlink
    (a repo's own CLAUDE.md -> AGENTS.md). Needed wherever paths recorded at
    different times are compared: /var vs /private/var on macOS, or any ledger
    written while a repository path still traversed a symlink.
    """
    if path is None:
        return None
    directory, name = os.path.split(path)
    if not directory:
        return path
    return os.path.join(os.path.realpath(directory), name)


def _owner(roots, path):
    """The most specific root that contains path, or None if no root does."""
    if path is None:
        return None
    matches = [root for root in roots if _within(path, root)]
    return max(matches, key=len) if matches else None


def create_install_actions(envset, home_dir, tree, filesystem):
    actions = []
    vfs = VirtualFS(filesystem)
    # The trees we consider ours, and so may rewrite.
    roots = envset.roots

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

        source = os.path.join(envset.root_for(envs[0]), *path)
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
            # Whether this file's own parent directories hit an error.
            blocked = False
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
                            blocked = True
                            break
                else:
                    action = ('mkdir', dirname)
                    if action not in actions:
                        mkdirs.insert(0, action)

            if not blocked:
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


def discover_legacy_envs(base_dir):
    """Environments as direct subdirectories of base_dir, sorted.

    Deprecated: any stray directory becomes an environment, and 'bin' is
    excluded only because that is where the tool used to live. Declare
    environments in config.toml instead. Sorted because os.listdir order is
    arbitrary and environment order should not be.
    """
    ignored_dirs = ['.git', 'bin']
    return sorted(env for env in os.listdir(base_dir)
                  if os.path.isdir(os.path.join(base_dir, env))
                  and env not in ignored_dirs)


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


def make_pull(env):
    pwd = os.getcwd()
    try:
        os.chdir(env.root)
        if _current_env_has_remote_upstream():
            log_verbose('Making pull in "{0}":'.format(env.label))
            process = subprocess.Popen(['git', 'pull'],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   encoding='utf-8')
            for line in process.stdout:
                log_verbose(' ' * 4 + line.strip())
    finally:
        os.chdir(pwd)


def update(args, processor=None, tree_builder=None):
    dry_run = args['--dry']
    home_dir = args['--home-dir']
    envset = load_envset(args)

    if not args['--skip-pull']:
        for env in envset:
            make_pull(env)

    # create a files tree
    if tree_builder is None:
        tree_builder = create_tree_from_filesystem
    tree = tree_builder(envset)

    fs = RealFS()

    # now, generate 'rm' actions for broken symlinks, among created
    # during previous 'dot update' invocation
    created_links_filename = ledger_path(args)
    created_links = read_ledger(created_links_filename, args)
    remove_actions = create_actions_to_remove_broken_symlinks(created_links, fs)

    # next, generate actions to create necessary symlinks
    actions = create_install_actions(envset, home_dir, tree, fs)

    if processor is None:
        processor = processor_dry if dry_run else processor_real

    created_links = processor(remove_actions + actions, created_links, fs)

    if not dry_run:
        write_ledger(created_links_filename, created_links)


def ledger_path(args):
    """Where the record of the links we created lives.

    Machine state, so ~/.local/state and not ~/.config: a restored config backup
    must not resurrect another machine's link ledger.
    """
    state_dir = (args.get('--state-dir')
                 or os.environ.get('DOTFILER_STATE_DIR')
                 or os.path.join('~', '.local', 'state', 'dotfiler'))
    # expanduser matters: docopt hands back its [default: ~/...] as a literal
    # string, which would otherwise create a directory actually named '~'.
    state_dir = os.path.expanduser(os.path.expandvars(state_dir))
    return os.path.join(state_dir, 'created-links')


def _parse_ledger(path):
    links = {}
    with open(path) as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            parts = line.split(' -> ')
            if len(parts) != 2:
                # A path containing ' -> ' used to raise ValueError here and
                # take the whole run down.
                log_error('{0}:{1}: unparseable ledger line, ignoring: {2}'.format(
                    path, lineno, line))
                continue
            links[parts[0]] = parts[1]
    return links


def read_ledger(path, args=None):
    if os.path.exists(path):
        return _parse_ledger(path)

    # Fallback so an existing installation keeps its history when the ledger
    # moves out of base_dir. Read-only: the next write goes to the new path.
    base_dir = (args or {}).get('--base-dir')
    if base_dir:
        legacy = os.path.join(base_dir, '.created-links')
        if os.path.exists(legacy):
            log_verbose('reading link ledger from {0}; it will be written to '
                        '{1} from now on.'.format(legacy, path))
            return _parse_ledger(legacy)
    return {}


def write_ledger(path, created_links):
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    with open(path, 'w') as f:
        f.writelines('{0} -> {1}\n'.format(*item)
                     for item in sorted(created_links.items()))


def prune(args):
    """Remove links we created that the environments no longer offer.

    Adding a pattern to a .dotignore does not unlink anything: the file still
    exists in the environment, so the dangling-link cleanup in update() never
    fires, and the file simply drops out of the tree. The result is a working
    symlink to a file dotfiler no longer manages, which would linger forever.
    This is what removes those.

    Deliberately a separate command rather than part of update(): update
    computes its install actions against the un-pruned filesystem, so pruning
    inside it could remove a path those actions still assume exists, and the two
    removals would then collide.

    Conservative by construction. A link is only removed when we recorded it, it
    still points where we recorded, and its environment either no longer has the
    file or now ignores it. Anything pointing outside the configured
    environments is reported and left alone.
    """
    dry_run = args['--dry']
    envset = load_envset(args)
    path = ledger_path(args)
    ledger = read_ledger(path, args)
    fs = RealFS()

    actions = []
    keep = {}
    dropped = 0
    for link, source in sorted(ledger.items()):
        if not fs.exists(link):
            # Already gone. Nothing to remove, just stop claiming it.
            log_verbose('record dropped, link no longer exists: {0}'.format(link))
            dropped += 1
            continue

        # The ledger may have been written before a path's ancestors were
        # resolved, so compare resolved forms on both sides.
        source_key = _resolve_parents(source)

        owner = envset.owns(source_key)
        if owner is None:
            # Could be an environment that left the config. We have no basis for
            # deciding, so say so and keep both the link and the record.
            log_error('{0} -> {1} points outside every configured '
                      'environment; leaving it alone.'.format(link, source))
            keep[link] = source
            continue

        if not (fs.is_symlink(link)
                and _resolve_parents(
                    _resolve_link(link, fs.get_symlink_target(link))) == source_key):
            # The path exists but is not our symlink any more — typically a
            # directory that became a real one so a tool could write into it, or
            # a file some installer replaced. The record asserts we own it, which
            # is no longer true, so drop the record. Nothing on disk is touched.
            log_verbose('record dropped, no longer our symlink: {0}'.format(link))
            dropped += 1
            continue

        missing = not fs.exists(source)
        ignored = owner.ignores(source_key)
        if missing or ignored:
            log_verbose('{0}: {1}'.format(
                'gone from ' + owner.label if missing
                else 'now ignored by ' + owner.label, source))
            actions.append(('rm', link))
        else:
            keep[link] = source

    processor = processor_dry if dry_run else processor_real
    processor(actions, {}, fs)

    print('{0} link(s) {1}, {2} stale record(s) {3}, {4} kept.'.format(
        len(actions), 'would be removed' if dry_run else 'removed',
        dropped, 'would be dropped' if dry_run else 'dropped',
        len(keep)))

    if not dry_run:
        write_ledger(path, keep)


def envs(args):
    """Print the resolved environments, for humans or for other tools.

    The JSON form exports the *compiled* ignore regex on purpose, so consumers
    (dot_adopt.py) never have to reimplement how patterns are assembled.
    """
    envset = load_envset(args)

    if args.get('--json'):
        import json
        print(json.dumps({
            'version': 1,
            'home_dir': args['--home-dir'],
            'state_dir': os.path.dirname(ledger_path(args)),
            'envs': [{'label': env.label,
                      'root': env.root,
                      'configured_root': env.configured_root,
                      'source': env.source,
                      'ignore_regex': env.ignore_re.pattern,
                      'ignore_path_regex': env.ignore_path_re.pattern,
                      'ignore_flags': ['IGNORECASE']}
                     for env in envset],
        }, indent=2))
        return

    for env in envset:
        print('{0}\t{1}'.format(env.label, env.root))


def status(args):
    envset = load_envset(args)

    cwd = os.getcwd()

    try:
        for env in envset:
            os.chdir(env.root)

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

                    # replace_ahead returns None for '##' lines with no ahead
                    # count; filter(None, ...) drops those and empty strings.
                    new_lines = [replace_ahead(line) for line in stdout.split('\n')]
                    lines.extend(line for line in new_lines if line)

                # and finally, print all findings
                if lines:
                    print(env.label)
                    print('\n'.join('  ' + line for line in lines))
            else:
                print(env.label)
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
        return None
    log_verbose('Cloning repository "{0} to "{1}" dir.'.format(url, env))
    subprocess.check_call(['git', 'clone', url, env])
    return env


def _default_clone_parent(args):
    """Where to clone a new environment.

    Environments no longer have to share a parent, so there is no base_dir to
    default to. Use --into, else the parent of the first configured environment,
    which is the common case (they live side by side in ~/dev).
    """
    into = args.get('--into')
    if into:
        return os.path.expanduser(os.path.expandvars(into))

    try:
        envset = load_envset(args)
    except SystemExit:
        envset = None
    if envset and len(envset):
        return os.path.dirname(envset.envs[0].root)

    raise SystemExit('Nowhere to clone into. Pass --into DIR.')


def add(args):
    urls = args['<url>']
    parent = _default_clone_parent(args)

    original_cwd = os.getcwd()
    os.chdir(parent)

    added = []
    try:
        for url in urls:
            name = _add_url(url)
            if name:
                added.append(os.path.join(parent, name))
    finally:
        os.chdir(original_cwd)

    if added:
        # Deliberately not editing the config: it is usually a tracked file in
        # one of the repositories, so the user should decide which one, and
        # whether the path belongs in the public or the private config.
        print('\nCloned. Add to {0}/config.toml (or conf.d/*.toml) to enable:\n'.format(
            default_config_dir()))
        for root in added:
            print('[[env]]\npath = "{0}"\n'.format(root))


COMMANDS = dict(update=update,
                status=status,
                add=add,
                envs=envs,
                prune=prune)
