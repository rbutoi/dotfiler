# coding: utf-8
from .core import *
from .core import _normalize_url, _compile_ignore, _within
from .virtual_fs import VirtualFS


def eq_(expected, got, msg=None):
    """Stand-in for nose.tools.eq_.

    nose is unmaintained and does not import on Python 3.10+, which left this
    suite unrunnable. Keeping the name and the (expected, got) argument order
    means all existing call sites stay byte-identical.
    """
    assert expected == got, msg or '\nexpected: {0!r}\n     got: {1!r}'.format(
        expected, got)


base_dir = '/home/art/.dotfiles'
home_dir = '/home/art'
create_tree = create_tree_from_text

# EnvSet.legacy fabricates root = base_dir/label, which is exactly the old
# layout — so every expected path in this file stays as it was and the suite
# remains a real before/after equivalence check on the env-identity refactor.
ENVS = EnvSet.legacy(base_dir,
                     ['base', 'develop', 'new', 'old', 'osx', 'zsh'],
                     ignore_patterns=[])


class FakeFilesystem(object):
    def __init__(self, text):
        """Parses text into inner filestructure representation, which is dict
        path -> (is_dir, link_target)
        """

        def parse_line(line):
            line = line.split('->', 1)
            link_target = line[1].strip() if len(line) > 1 else None
            source = line[0].strip()
            is_dir = source.endswith('/')
            return source.rstrip('/'), (is_dir, link_target)

        lines = [line.strip() for line in text.split('\n')]
        lines = map(parse_line, lines)
        self.structure = dict(lines)

    def exists(self, path):
        return path in self.structure

    def is_symlink(self, path):
        return bool(self.structure.get(path, (None, False))[1])

    def get_symlink_target(self, path):
        return self.structure[path][1]

    def realpath(self, path):
        parts = path.split('/')
        for idx in range(1, len(parts) + 1):
            dirname = '/'.join(parts[:idx])
            if self.is_symlink(dirname):
                real_dirname = self.get_symlink_target(dirname)
                parts[:idx] = real_dirname.split('/')
        return '/'.join(parts)

    def rm(self, path):
        del self.structure[path]

    def mkdir(self, path):
        self.structure[path] = (True, None)

    def symlink(self, source, link_name):
        self.structure[link_name] = (False, source)

    link = symlink


def test_fakefs_realpath2():
    filesystem = FakeFilesystem("""
    /home/art/.zsh/ -> /home/art/.dotfiles/zsh/.zsh
    /home/art/.zsh/the-file
    """)
    eq_('/home/art/.dotfiles/zsh/.zsh/the-file',
        filesystem.realpath('/home/art/.zsh/the-file'))


# START: tests of test function for creation of the test
# directory tree from text description
# in production tree will be built from real filesystem


def test_create_tree_simple_file():
    text = """
    base/.zsh
    """
    tree = [File('.zsh', envs=['base'])]
    eq_(tree, create_tree(text))


def test_create_tree_empty_dir():
    text = """
    base/.zsh/
    """
    tree = [Dir('.zsh', envs=['base'], children=[])]
    eq_(tree, create_tree(text))


def test_create_tree_non_empty_dir():
    text = """
    base/.zshrc
    base/.bashrc
    """
    tree = [File('.bashrc', envs=['base']),
            File('.zshrc', envs=['base'])]
    eq_(tree, create_tree(text))


def test_create_tree_dir_with_subdir():
    text = """
    base/.zsh/aliases
    """
    tree = [Dir('.zsh', envs=['base'], children=[File('aliases', envs=['base'])])]
    eq_(tree, create_tree(text))

def test_create_tree_dir_with_two_files():
    text = """
    base/.zsh/aliases
    base/.zsh/functions
    """
    tree = [Dir('.zsh', envs=['base'], children=[
               File('aliases', envs=['base']),
               File('functions', envs=['base'])])]
    eq_(tree, create_tree(text))

def test_create_less_complex_tree():
    text = """
    base/.zsh/simple
    develop/.zsh/complex
    """
    tree = [Dir('.zsh', envs=['base', 'develop'], children=[
        File('complex', envs=['develop']),
        File('simple', envs=['base'])])]
    eq_(tree, create_tree(text))


def test_create_more_complex_tree():
    text = """
    base/.zsh/conf.d/simple
    base/.zsh/some-config
    develop/.zsh/conf.d/complex
    """
    tree = [Dir('.zsh', envs=['base', 'develop'], children=[
        Dir('conf.d', envs=['base', 'develop'], children=[
            File('complex', envs=['develop']),
            File('simple', envs=['base'])]),
        File('some-config', envs=['base'])])]
    eq_(tree, create_tree(text))


def test_create_more_complex_tree_with_one_more_file():
    text = """
    develop/.zshrc
    base/.zsh/conf.d/simple
    develop/.zsh/conf.d/complex
    """
    tree = [Dir('.zsh', envs=['base', 'develop'], children=[
                Dir('conf.d', envs=['base', 'develop'], children=[
                    File('complex', envs=['develop']),
                    File('simple', envs=['base'])])]),
            File('.zshrc', envs=['develop']),
    ]
    eq_(tree, create_tree(text))


def test_create_even_more_complex_tree():
    text = """
    base/.zshrc
    base/.zsh/aliases/simple
    develop/.emacsrc
    develop/.zsh/aliases/git
    """
    tree = [File('.emacsrc', envs=['develop']),
            Dir('.zsh', envs=['base', 'develop'], children=[
                Dir('aliases', envs=['base', 'develop'], children=[
                    File('git', envs=['develop']),
                    File('simple', envs=['base'])])]),
            File('.zshrc', envs=['base'])]
    eq_(tree, create_tree(text))

# END: creating tree tests


# START: Tests for different cases

def test_actions_simple_link():
    """Нет такого файла - сделать симлинк."""
    filesystem = FakeFilesystem("")
    tree = create_tree("base/.zshrc")
    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('link', '/home/art/.dotfiles/base/.zshrc', '/home/art/.zshrc')],
        actions)


def test_actions_already_linked():
    """Файл есть, это симлинк такой же как нужно создать - оставить как есть."""
    filesystem = FakeFilesystem("/home/art/.zshrc -> /home/art/.dotfiles/base/.zshrc")
    tree = create_tree("base/.zshrc")
    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('already-linked', '/home/art/.dotfiles/base/.zshrc', '/home/art/.zshrc')],
        actions)


def test_actions_link_only_parent_dir():
    """Если внутри директории файлы только одного окружения, то линкуется сама директория, а не файлы."""
    filesystem = FakeFilesystem("")
    tree = create_tree("""
    base/.zsh/aliases
    base/.zsh/functions
    """)
    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('link', '/home/art/.dotfiles/base/.zsh', '/home/art/.zsh')],
        actions)


def test_actions_link_separate_files_from_different_modules():
    """Если внутри директории файлы разных окружений, то директорию создаем, а файлы линкуем в нее. Для создания симлинка создаем все промежуточные директории."""
    filesystem = FakeFilesystem("")
    tree = create_tree("""
    base/.zsh/conf.d/aliases
    develop/.zsh/conf.d/git-completions
    """)
    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('mkdir', '/home/art/.zsh'),
         ('mkdir', '/home/art/.zsh/conf.d'),
         ('link', '/home/art/.dotfiles/base/.zsh/conf.d/aliases', '/home/art/.zsh/conf.d/aliases'),
         ('link', '/home/art/.dotfiles/develop/.zsh/conf.d/git-completions', '/home/art/.zsh/conf.d/git-completions')],
        actions)


def test_actions_same_file_in_different_evns_is_error():
    """Если один и тот же файл есть в разных окружениях, то они выдаем ошибку о конфликте."""
    filesystem = FakeFilesystem("")
    tree = create_tree("""
    base/.zsh/aliases
    develop/.zsh/aliases
    """)
    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('error', 'File .zsh/aliases exists in more then one environments: base, develop')],
        actions)


def test_actions_file_exists():
    """Файл есть и это не симлинк – сообщение об ошибке."""
    filesystem = FakeFilesystem("/home/art/.zshrc")
    tree = create_tree("base/.zshrc")

    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('error', 'File /home/art/.zshrc already exists, can\'t make symlink instead of it.')],
        actions)


def test_actions_file_exists_does_not_skip_later_files():
    """A real file in the way is reported, and the files after it are still linked."""
    filesystem = FakeFilesystem("/home/art/.bashrc")
    tree = create_tree("""
    base/.bashrc
    base/.zsh/aliases
    """)

    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('error', 'File /home/art/.bashrc already exists, can\'t make symlink instead of it.'),
         ('link', '/home/art/.dotfiles/base/.zsh', '/home/art/.zsh')],
        actions)


def test_actions_link_exists_and_its_not_to_dotfiles():
    """Симлинк есть и ведет не внутрь .dotfiles - показать сообщение об ошибке."""
    filesystem = FakeFilesystem("/home/art/.zshrc -> /home/art/.zsh/zshrc")
    tree = create_tree("base/.zshrc")

    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('error', 'File /home/art/.zshrc is a symlink to /home/art/.zsh/zshrc, please, remove it manually if you really want to replace it.')],
        actions)


def test_actions_link_exists_and_it_is_to_some_other_dotfile():
    """Файл есть и это симлинк на что-то другое из .dotfiles - удалить старый симлинк и создать новый."""
    filesystem = FakeFilesystem("/home/art/.zshrc -> /home/art/.dotfiles/old/.zshrc")
    tree = create_tree("new/.zshrc")

    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('rm', '/home/art/.zshrc'),
         ('link', '/home/art/.dotfiles/new/.zshrc', '/home/art/.zshrc')],
        actions)


def test_actions_intermediate_dir_is_symlink_to_outer_space():
    """Если промежуточная директория — симлинк, ведущий вовне, выводим сообщение об ошибке и больше не делаем ничего."""
    filesystem = FakeFilesystem("/home/art/.zsh/ -> /home/art/.other-dotfiles/.zsh")
    tree = create_tree("""
    base/.zsh/aliases
    develop/.zsh/git-completions
    """)

    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('error', 'Intermediate directory /home/art/.zsh is a symlink to /home/art/.other-dotfiles/.zsh, please remove it manually.')],
        actions)


def test_actions_intermediate_dir_is_symlink_to_other_dotfile_dir():
    """Если промежуточная директория симлинк и ведет внутрь dotfiles, удаляем его перед созданием директории."""
    filesystem = FakeFilesystem("/home/art/.zsh/ -> /home/art/.dotfiles/base/.zsh")
    tree = create_tree("""
    base/.zsh/aliases
    develop/.zsh/git-completions
    """)

    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('rm', '/home/art/.zsh'),
         ('mkdir', '/home/art/.zsh'),
         ('link', '/home/art/.dotfiles/base/.zsh/aliases', '/home/art/.zsh/aliases'),
         ('link', '/home/art/.dotfiles/develop/.zsh/git-completions', '/home/art/.zsh/git-completions')],
        actions)


def test_actions_complex_example_where_intermediate_dir_is_symlink_to_other_dotfile_dir():
    """Если промежуточная директория симлинк и ведет внутрь dotfiles, но большая глубина вложенности."""
    filesystem = FakeFilesystem("""
    /home/art/.zsh/ -> /home/art/.dotfiles/base/.zsh
    /home/art/.zsh/conf.d/
    /home/art/.zsh/conf.d/aliases
    /home/art/.zsh/cache/
    /home/art/.zsh/cache/some-cached-data
    /home/art/.zsh/prompt_colors
    """)
    tree = create_tree("""
    base/.zsh/conf.d/aliases
    base/.zsh/cache/blah
    base/.zsh/prompt_colors
    develop/.zsh/conf.d/git-completions
    """)

    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('rm', '/home/art/.zsh'),
         ('mkdir', '/home/art/.zsh'),
         ('link', '/home/art/.dotfiles/base/.zsh/cache', '/home/art/.zsh/cache'),
         ('mkdir', '/home/art/.zsh/conf.d'),
         ('link', '/home/art/.dotfiles/base/.zsh/conf.d/aliases', '/home/art/.zsh/conf.d/aliases'),
         ('link', '/home/art/.dotfiles/develop/.zsh/conf.d/git-completions', '/home/art/.zsh/conf.d/git-completions'),
         ('link', '/home/art/.dotfiles/base/.zsh/prompt_colors', '/home/art/.zsh/prompt_colors')],
        actions)


def test_actions_complex_example_where_intermediate_dir_exists_and_contains_some_files():
    """Если промежуточная директория существует и содержит файлы не контролируемые через dotfiler."""
    # this test was created to check issue #15
    # https://github.com/svetlyak40wt/dotfiler/issues/15

    filesystem = FakeFilesystem("""
    /home/art/.emacs.d/
    /home/art/.emacs.d/custom.el
    """)
    tree = create_tree("""
    base/.emacs.d/config/base.el
    base/.emacs.d/init.el
    """)

    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('link',
          '/home/art/.dotfiles/base/.emacs.d/config',
          '/home/art/.emacs.d/config'),
         ('link',
          '/home/art/.dotfiles/base/.emacs.d/init.el',
          '/home/art/.emacs.d/init.el')],
        actions)


def test_fakefs_realpath():
    filesystem = FakeFilesystem("""
    /home/art/.zsh/alias -> /home/art/.dotfiles/base/.zsh/alias
    """)
    eq_('/home/art/.dotfiles/base/.zsh/alias',
        filesystem.realpath('/home/art/.zsh/alias'))


def test_actions_complex_when_dir_created_and_link_already_created_too():
    """Если промежуточная директория создана, и там уже есть симлинк, который ведет в
    нужное место внутри dotfiles, то нужно выводить already-linked."""
    filesystem = FakeFilesystem("""
    /home/art/.zsh/
    /home/art/.zsh/aliases  -> /home/art/.dotfiles/base/.zsh/aliases
    """)
    tree = create_tree("""
    base/.zsh/aliases
    develop/.zsh/git-completions
    """)

    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('already-linked', '/home/art/.dotfiles/base/.zsh/aliases', '/home/art/.zsh/aliases'),
         ('link', '/home/art/.dotfiles/develop/.zsh/git-completions', '/home/art/.zsh/git-completions'),
     ], actions)


# END: Tests for different cases


# Start VirtualFS tests
def test_pass_is_symlink_and_get_symlink_target_to_underlying_fs():
    base_fs = FakeFilesystem("""
    /home/art/.zsh/ -> /home/art/.dotfiles/zsh
    """)
    fs = VirtualFS(base_fs)

    eq_(True, base_fs.is_symlink('/home/art/.zsh'))
    eq_(True, fs.is_symlink('/home/art/.zsh'))

    eq_('/home/art/.dotfiles/zsh', base_fs.get_symlink_target('/home/art/.zsh'))
    eq_('/home/art/.dotfiles/zsh', fs.get_symlink_target('/home/art/.zsh'))


def test_rm_file():
    base_fs = FakeFilesystem("""
    /home/art/.zsh/aliases
    """)
    fs = VirtualFS(base_fs)

    fs.rm('/home/art/.zsh/aliases')
    eq_(True, base_fs.exists('/home/art/.zsh/aliases'))
    eq_(False, fs.exists('/home/art/.zsh/aliases'))


def test_rm_dir():
    base_fs = FakeFilesystem("""
    /home/art/.zsh/aliases
    """)
    fs = VirtualFS(base_fs)

    fs.rm('/home/art/.zsh')
    eq_(True, base_fs.exists('/home/art/.zsh/aliases'))
    eq_(False, fs.exists('/home/art/.zsh'))
    eq_(False, fs.exists('/home/art/.zsh/aliases'))


def test_mkdir():
    base_fs = FakeFilesystem("""
    /home/art/.zsh/aliases
    """)
    fs = VirtualFS(base_fs)

    fs.mkdir('/home/art/.vim')
    eq_(False, base_fs.exists('/home/art/.vim'))
    eq_(True, fs.exists('/home/art/.vim'))


def test_ln_file():
    base_fs = FakeFilesystem("""
    /home/art/.zsh/
    /home/art/.dotfiles/zsh/aliases
    """)
    fs = VirtualFS(base_fs)

    fs.link('/home/art/.dotfiles/zsh/aliases', '/home/art/.zsh/aliases')
    eq_(False, base_fs.exists('/home/art/.zsh/aliases'))
    eq_(True, fs.exists('/home/art/.zsh/aliases'))
    eq_(True, fs.is_symlink('/home/art/.zsh/aliases'))
    eq_('/home/art/.dotfiles/zsh/aliases', fs.get_symlink_target('/home/art/.zsh/aliases'))


def test_ln_dir():
    base_fs = FakeFilesystem("""
    /home/art/.dotfiles/zsh/aliases
    """)
    fs = VirtualFS(base_fs)

    fs.link('/home/art/.dotfiles/zsh', '/home/art/.zsh')
    eq_(False, base_fs.exists('/home/art/.zsh'))
    eq_(True, fs.exists('/home/art/.zsh'))
    eq_(True, fs.exists('/home/art/.zsh/aliases'))
    eq_('/home/art/.dotfiles/zsh/aliases', fs.realpath('/home/art/.zsh/aliases'))


def test_url_normalizer():
    eq_(('https://github.com/svetlyak40wt/dot-tmux', 'tmux'),
        _normalize_url('https://github.com/svetlyak40wt/dot-tmux'))
    eq_(('git@github.com:svetlyak40wt/dot-tmux.git', 'tmux'),
        _normalize_url('git@github.com:svetlyak40wt/dot-tmux.git'))
    eq_(('https://github.com/svetlyak40wt/dot-tmux', 'tmux'),
        _normalize_url('svetlyak40wt/dot-tmux'))
    eq_(('git:git-private/dot-private.git', 'private'),
        _normalize_url('git:git-private/dot-private.git'))


def test_remove_broken_symlinks():
    """Symlink 'aliases' now missing from env 'zsh', so we have to remove it."""
    fs = FakeFilesystem("""
    # this symlink's target disappeared and symlink should be removed
    /home/art/.zsh/aliases -> /home/art/.dotfiles/zsh/.zsh/aliases

    # this symlink's target exists and it is ok
    /home/art/.zsh/functions -> /home/art/.dotfiles/zsh/.zsh/functions
    /home/art/.dotfiles/zsh/.zsh/functions

    # this symlink's target exists and but now it points to the different
    # file than it was after last 'dot update' call. Just ignore it.
    /home/art/.zsh/prompt -> /home/art/local/.zsh-prompt
    /home/art/local/.zsh-prompt
    """)

    created_links = {'/home/art/.zsh/aliases': '/home/art/.dotfiles/zsh/.zsh/aliases',
                     '/home/art/.zsh/functions': '/home/art/.dotfiles/zsh/.zsh/functions',
                     '/home/art/.zsh/prompt': '/home/art/.dotfiles/zsh/.zsh/prompt'}
    actions = create_actions_to_remove_broken_symlinks(created_links, fs)
    eq_([('rm', '/home/art/.zsh/aliases')], actions)


def test_osx_library_already_exists_and_we_should_symlink_into_it():
    """Symlink 'aliases' now missing from env 'zsh', so we have to remove it."""
    fs = FakeFilesystem("""
    # this symlink's target disappeared and symlink should be removed
    /home/art/Library
    """)

    tree = create_tree("""
    osx/Library/KeyBindings/DefaultKeyBinding.dict
    """)

    actions = create_install_actions(ENVS, home_dir, tree, fs)
    eq_([('link', '/home/art/.dotfiles/osx/Library/KeyBindings', '/home/art/Library/KeyBindings'),
     ], actions)


# START: regression tests for bugs found while forking


def test_create_tree_empty_dir_stays_a_childless_dir():
    """A trailing separator means an empty directory, i.e. a Dir with no children.

    The recursion terminates on an empty first path *component*, not on an
    empty entry list. Getting that wrong turns this into File('').
    """
    eq_([Dir('.zsh', envs=['base'], children=[])],
        create_tree('base/.zsh/'))


def test_tree_children_are_reusable():
    """children must be a real list, not a lazily-consumed iterator."""
    tree = create_tree('base/.zsh/aliases')
    eq_(1, len(tree[0].children))
    repr(tree)                              # used to consume children
    eq_(1, len(tree[0].children))


def test_ownership_is_bounded_at_a_path_separator():
    """A sibling directory sharing base_dir's name prefix is not ours.

    '/home/art/.dotfiles-backup/...' must not be adopted just because it
    startswith('/home/art/.dotfiles').
    """
    filesystem = FakeFilesystem(
        '/home/art/.zshrc -> /home/art/.dotfiles-backup/base/.zshrc')
    tree = create_tree('base/.zshrc')

    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('error', 'File /home/art/.zshrc is a symlink to /home/art/.dotfiles-backup/base/.zshrc, please, remove it manually if you really want to replace it.')],
        actions)


def test_relative_symlink_value_resolves_before_ownership_test():
    """os.readlink may return a relative path; resolve it before judging it.

    The link lives in /home/art, so '.dotfiles/base/.zshrc' resolves to
    /home/art/.dotfiles/base/.zshrc, which is ours: already-linked, not a
    foreign symlink.
    """
    filesystem = FakeFilesystem(
        '/home/art/.zshrc -> .dotfiles/base/.zshrc')
    tree = create_tree('base/.zshrc')

    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('already-linked', '/home/art/.dotfiles/base/.zshrc', '/home/art/.zshrc')],
        actions)


def test_link_onto_an_intra_repo_symlink_is_already_linked():
    """CLAUDE.md -> AGENTS.md inside the env must not make the link invisible.

    Resolving the whole chain lands on AGENTS.md while source is CLAUDE.md, so
    the old test matched nothing and emitted no action at all — the file was
    silently unmanaged.
    """
    filesystem = FakeFilesystem("""
    /home/art/CLAUDE.md -> /home/art/.dotfiles/base/CLAUDE.md
    /home/art/.dotfiles/base/CLAUDE.md -> /home/art/.dotfiles/base/AGENTS.md
    /home/art/.dotfiles/base/AGENTS.md
    """)
    tree = create_tree('base/CLAUDE.md')

    actions = create_install_actions(ENVS, home_dir, tree, filesystem)
    eq_([('already-linked', '/home/art/.dotfiles/base/CLAUDE.md', '/home/art/CLAUDE.md')],
        actions)


def test_already_linked_is_recorded_in_the_ledger():
    """An existing link must end up in created_links, or it can never be cleaned up."""
    fs = FakeFilesystem('/home/art/.zshrc -> /home/art/.dotfiles/base/.zshrc')
    actions = [('already-linked', '/home/art/.dotfiles/base/.zshrc', '/home/art/.zshrc')]

    created_links = processor_real(actions, {}, fs)
    eq_({'/home/art/.zshrc': '/home/art/.dotfiles/base/.zshrc'}, created_links)


def test_virtualfs_subtree_stays_absent_after_rm_then_mkdir():
    """rm+mkdir leaves the subtree reading as absent, and that is correct.

    This pair is what create_install_actions emits when an intermediate
    directory is one of our symlinks. Replacing the symlink with a real
    directory leaves it empty, so nothing underneath exists any more — even
    though the underlying filesystem, which reads fall through to, still
    reports the symlink's old contents. See the note in virtual_fs.rm().
    """
    base_fs = FakeFilesystem("""
    /home/art/.zsh/ -> /home/art/.dotfiles/base/.zsh
    /home/art/.zsh/cache/some-cached-data
    """)
    fs = VirtualFS(base_fs)

    fs.rm('/home/art/.zsh')
    fs.mkdir('/home/art/.zsh')
    eq_(False, fs.exists('/home/art/.zsh/cache'))


def test_realfs_rm_tolerates_a_missing_path():
    """Duplicate rm actions must not abort the run before the ledger is written."""
    import tempfile
    from .real_filesystem import RealFS

    with tempfile.TemporaryDirectory() as tmp:
        victim = tmp + '/gone'
        RealFS().symlink(tmp, victim)
        RealFS().rm(victim)
        RealFS().rm(victim)                 # used to raise FileNotFoundError


# END: regression tests


# START: environment layer


def test_envs_at_unrelated_absolute_roots():
    """Environments need not share a parent directory."""
    envset = EnvSet([Env('/srv/a', ignore_patterns=[]),
                     Env('/opt/b', ignore_patterns=[])])
    filesystem = FakeFilesystem("")
    tree = create_tree("""
    a/.zshrc
    b/.bashrc
    """)

    actions = create_install_actions(envset, home_dir, tree, filesystem)
    eq_([('link', '/opt/b/.bashrc', '/home/art/.bashrc'),
         ('link', '/srv/a/.zshrc', '/home/art/.zshrc')],
        actions)


def test_env_label_defaults_to_basename_and_can_be_overridden():
    eq_('dotfiles', Env('/home/art/dev/dotfiles', ignore_patterns=[]).label)
    eq_('pub', Env('/home/art/dev/dotfiles', label='pub', ignore_patterns=[]).label)


def test_duplicate_env_labels_are_rejected():
    """Two repos named dotfiles in different parents would silently collide."""
    try:
        EnvSet([Env('/srv/dotfiles', ignore_patterns=[]),
                Env('/opt/dotfiles', ignore_patterns=[])])
    except ValueError as e:
        assert 'share the label' in str(e), str(e)
    else:
        raise AssertionError('expected ValueError for duplicate labels')


def test_envset_owns_is_bounded_at_a_separator():
    envset = EnvSet([Env('/home/art/.dots', ignore_patterns=[])])
    eq_('.dots', envset.owns('/home/art/.dots/dotfiles/.zshrc').label)
    eq_('.dots', envset.owns('/home/art/.dots').label)
    eq_(None, envset.owns('/home/art/.dots-backup/x'))
    eq_(None, envset.owns('/home/art/elsewhere'))


def test_ignore_patterns_are_anchored_basename_regexes():
    """Locks in the historical semantics, quirks included."""
    ignore = _compile_ignore(['readme.*', r'.*\.sw.'])
    assert ignore.match('README.md') is not None      # case-insensitive
    assert ignore.match('readme') is not None
    assert ignore.match('.foo.swp') is not None
    assert ignore.match('notes.md') is None
    # A regex, not a glob: '.' matches any character. Kept deliberately.
    assert _compile_ignore(['.gitignore']).match('agitignore') is not None


def test_no_ignore_patterns_ignores_nothing():
    eq_(None, _compile_ignore([]).match('anything'))


# END: environment layer


# START: per-env ignore and prune


def test_per_env_ignore_is_independent():
    """A pattern in one environment's .dotignore must not affect another."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        a, b = os.path.join(tmp, 'a'), os.path.join(tmp, 'b')
        for d in (a, b):
            os.mkdir(d)
            open(os.path.join(d, 'shared.md'), 'w').close()
        with open(os.path.join(a, '.dotignore'), 'w') as f:
            f.write('shared.md\n')

        envset = EnvSet.from_specs([(a, None, None), (b, None, None)])
        tree = create_tree_from_filesystem(envset)

        names = sorted(node.name for node in tree)
        # a/shared.md ignored, b/shared.md kept, and neither .dotignore linked.
        eq_(['shared.md'], names)
        eq_(['b'], tree[0].envs)


def test_env_label_with_a_separator_is_rejected():
    try:
        Env('/tmp/x', label='a/b')
    except ValueError:
        return
    raise AssertionError('a label containing os.sep was accepted')


def test_ignored_directory_takes_its_contents_along():
    """A pattern naming a directory ignores the files under it."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        env_dir = os.path.join(tmp, 'env')
        os.makedirs(os.path.join(env_dir, 'tools', 'proj'))
        open(os.path.join(env_dir, 'tools', 'proj', 'main.py'), 'w').close()
        open(os.path.join(env_dir, '.zshrc'), 'w').close()
        with open(os.path.join(env_dir, '.dotignore'), 'w') as f:
            f.write('tools\n')

        tree = create_tree_from_filesystem(EnvSet.from_specs([(env_dir, None, None)]))
        eq_(['.zshrc'], sorted(node.name for node in tree))


def test_leading_slash_anchors_a_pattern_at_the_root():
    """'/CLAUDE.md' drops the root file but keeps .claude/CLAUDE.md, and the
    walk and prune agree on it."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        env_dir = os.path.join(tmp, 'env')
        os.makedirs(os.path.join(env_dir, '.claude'))
        os.makedirs(os.path.join(env_dir, 'docs', 'sub'))
        for rel in ('CLAUDE.md', '.claude/CLAUDE.md', 'docs/sub/notes.md'):
            open(os.path.join(env_dir, rel), 'w').close()
        with open(os.path.join(env_dir, '.dotignore'), 'w') as f:
            f.write('/CLAUDE\\.md\n/docs/sub\n')

        envset = EnvSet.from_specs([(env_dir, None, None)])
        tree = create_tree_from_filesystem(envset)
        eq_(['.claude'], sorted(node.name for node in tree))
        eq_(['CLAUDE.md'], [node.name for node in tree[0].children])

        env = list(envset)[0]
        assert env.ignores(os.path.join(env.root, 'CLAUDE.md'))
        assert not env.ignores(os.path.join(env.root, '.claude', 'CLAUDE.md'))
        assert env.ignores(os.path.join(env.root, 'docs', 'sub', 'notes.md'))


def test_env_dotignore_is_never_linked():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        env_dir = os.path.join(tmp, 'env')
        os.mkdir(env_dir)
        open(os.path.join(env_dir, '.dotignore'), 'w').close()
        open(os.path.join(env_dir, '.keepme'), 'w').close()

        envset = EnvSet.from_specs([(env_dir, None, None)])
        eq_(['.keepme'], sorted(n.name for n in create_tree_from_filesystem(envset)))


def test_explicit_envs_still_read_the_machine_dotignore(monkeypatch):
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        config_dir = os.path.join(tmp, 'config')
        env_dir = os.path.join(tmp, 'env')
        os.makedirs(config_dir)
        os.makedirs(env_dir)
        with open(os.path.join(config_dir, 'dotignore'), 'w') as f:
            f.write('/\\.bashrc\n')
        for name in ('.bashrc', '.zshrc'):
            open(os.path.join(env_dir, name), 'w').close()
        monkeypatch.setenv('DOTFILER_CONFIG_DIR', config_dir)

        envset = load_envset({'--env': [env_dir]})
        eq_(['.zshrc'], sorted(n.name for n in create_tree_from_filesystem(envset)))


def _prune_fixture(tmp):
    """An environment, a $HOME, one linked file, and a ledger describing it."""
    env_dir = os.path.join(tmp, 'env')
    home = os.path.join(tmp, 'home')
    state = os.path.join(tmp, 'state')
    os.makedirs(env_dir)
    os.makedirs(home)
    os.makedirs(state)

    source = os.path.join(env_dir, '.zshrc')
    link = os.path.join(home, '.zshrc')
    open(source, 'w').close()
    os.symlink(source, link)
    write_ledger(os.path.join(state, 'created-links'), {link: source})

    return {'--dry': False, '--verbose': False, '--home-dir': home,
            '--state-dir': state, '--env': [env_dir], '--base-dir': None}, link, source


def test_prune_removes_a_link_that_became_ignored():
    """The motivating case: adding a pattern does not itself unlink anything."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        args, link, source = _prune_fixture(tmp)
        with open(os.path.join(os.path.dirname(source), '.dotignore'), 'w') as f:
            f.write('.zshrc\n')

        prune(args)
        eq_(False, os.path.lexists(link))
        eq_(True, os.path.exists(source))        # the file itself is untouched


def test_prune_removes_a_link_under_a_directory_that_became_ignored():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        args, link, source = _prune_fixture(tmp)
        env_dir = os.path.dirname(source)
        # The link's own basename ('proj') matches nothing; only its parent does.
        inner_source = os.path.join(env_dir, 'tools', 'proj')
        inner_link = os.path.join(args['--home-dir'], 'proj')
        os.makedirs(inner_source)
        os.symlink(inner_source, inner_link)
        write_ledger(os.path.join(args['--state-dir'], 'created-links'),
                     {link: source, inner_link: inner_source})
        with open(os.path.join(env_dir, '.dotignore'), 'w') as f:
            f.write('tools\n')

        prune(args)
        eq_(False, os.path.lexists(inner_link))
        eq_(True, os.path.lexists(link))           # unrelated link kept


def test_prune_leaves_a_still_managed_link_alone():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        args, link, source = _prune_fixture(tmp)
        prune(args)
        eq_(True, os.path.lexists(link))


def test_prune_dry_run_changes_nothing():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        args, link, source = _prune_fixture(tmp)
        with open(os.path.join(os.path.dirname(source), '.dotignore'), 'w') as f:
            f.write('.zshrc\n')
        args['--dry'] = True

        prune(args)
        eq_(True, os.path.lexists(link))


def test_prune_does_not_touch_paths_outside_configured_envs():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        args, link, source = _prune_fixture(tmp)
        outside = os.path.join(tmp, 'elsewhere')
        os.makedirs(outside)
        stray_source = os.path.join(outside, '.vimrc')
        stray_link = os.path.join(args['--home-dir'], '.vimrc')
        open(stray_source, 'w').close()
        os.symlink(stray_source, stray_link)
        write_ledger(os.path.join(args['--state-dir'], 'created-links'),
                     {link: source, stray_link: stray_source})

        prune(args)
        eq_(True, os.path.lexists(stray_link))


def test_nested_env_claims_ownership_over_ignored_parent_dir():
    """A nested sub-env must not be pruned when its parent ignores the subdir."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        parent = os.path.join(tmp, 'dotfiles')
        sub = os.path.join(parent, 'profiles', 'work')
        home = os.path.join(tmp, 'home')
        state = os.path.join(tmp, 'state')
        os.makedirs(sub)
        os.makedirs(home)
        os.makedirs(state)

        with open(os.path.join(parent, '.dotignore'), 'w') as f:
            f.write('/profiles\n')

        parent_src = os.path.join(parent, '.zshrc')
        sub_src = os.path.join(sub, '.workrc')
        open(parent_src, 'w').close()
        open(sub_src, 'w').close()

        args = {
            '--dry': False, '--verbose': False, '--home-dir': home,
            '--state-dir': state, '--env': [parent, sub], '--base-dir': None,
            '--force': False, '--skip-pull': True,
        }
        update(args)
        eq_(parent_src, os.readlink(os.path.join(home, '.zshrc')))
        eq_(sub_src, os.readlink(os.path.join(home, '.workrc')))

        prune(args)
        eq_(True, os.path.lexists(os.path.join(home, '.zshrc')))
        eq_(True, os.path.lexists(os.path.join(home, '.workrc')))


def test_toml_env_config_fallback_without_tomllib(monkeypatch):
    """_load_toml_env_config parses [[env]] files when tomllib is absent (<3.11)."""
    import tempfile
    import dot.core as core

    monkeypatch.setattr(core, 'tomllib', None)
    with tempfile.TemporaryDirectory() as tmp:
        cfg = os.path.join(tmp, 'machine.toml')
        with open(cfg, 'w') as f:
            f.write(
                '# leading comment\n'
                '\n'
                '[[env]] # table comment\n'
                'path = "~/dev/dotfiles/profiles/studio" # inline comment\n'
                'label = "studio"\n'
                '\n'
                '[[env]]\n'
                "path = '~/dev/#dir' # single quotes with # inside not stripped\n"
            )
        data = core._load_toml_env_config(cfg)
        eq_({'env': [
            {'path': '~/dev/dotfiles/profiles/studio', 'label': 'studio'},
            {'path': '~/dev/#dir'},
        ]}, data)


# END: per-env ignore and prune


# START: dot-relocate


def _load_relocate():
    """bin/dot-relocate is a script, not a module; load it by path."""
    import importlib.machinery
    import importlib.util
    import pathlib
    path = pathlib.Path(__file__).resolve().parents[2] / 'dot-relocate'
    # An explicit loader: spec_from_file_location returns None for a filename
    # with no recognised extension, and this one is a bare executable.
    loader = importlib.machinery.SourceFileLoader('dot_relocate', str(path))
    spec = importlib.util.spec_from_loader('dot_relocate', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_relocate_finds_links_into_the_moving_root_only():
    import tempfile
    rel = _load_relocate()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        env = os.path.join(tmp, 'env')
        other = os.path.join(tmp, 'other')
        home = os.path.join(tmp, 'home')
        os.makedirs(os.path.join(home, 'deep', 'er'))
        os.makedirs(env)
        os.makedirs(other)
        for d in (env, other):
            open(os.path.join(d, 'f'), 'w').close()

        os.symlink(os.path.join(env, 'f'), os.path.join(home, 'wanted'))
        os.symlink(os.path.join(env, 'f'), os.path.join(home, 'deep', 'er', 'wanted2'))
        os.symlink(os.path.join(other, 'f'), os.path.join(home, 'unwanted'))
        # A sibling whose name merely shares the prefix must not match.
        os.symlink(env + '-backup/f', os.path.join(home, 'prefix-trap'))

        found = rel.find_links(home, [env], max_depth=8)
        eq_(sorted([os.path.join(home, 'wanted'),
                    os.path.join(home, 'deep', 'er', 'wanted2')]),
            sorted(link for link, _, _ in found))


def test_relocate_rewrites_a_link_atomically_without_following_it():
    import tempfile
    rel = _load_relocate()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        old = os.path.join(tmp, 'old')
        new = os.path.join(tmp, 'new')
        os.makedirs(old)
        os.makedirs(new)
        open(os.path.join(new, 'f'), 'w').close()

        link = os.path.join(tmp, 'link')
        os.symlink(os.path.join(old, 'f'), link)          # dangling for now

        rel.rewrite_link(link, os.path.join(old, 'f'), old, new)
        eq_(os.path.join(new, 'f'), os.readlink(link))
        eq_(True, os.path.exists(link))                   # resolves now
        eq_(False, os.path.lexists(link + '.dotreloc'))   # no leftover temp


def test_relocate_link_rewrite_is_idempotent():
    """A re-run must leave an already-rewritten link alone, so a crash resumes."""
    import tempfile
    rel = _load_relocate()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        old, new = os.path.join(tmp, 'old'), os.path.join(tmp, 'new')
        os.makedirs(new)
        link = os.path.join(tmp, 'link')
        os.symlink(os.path.join(new, 'f'), link)

        # find_links is what makes it idempotent: nothing still names `old`.
        eq_([], rel.find_links(tmp, [old], max_depth=8))


def test_relocate_rewrites_only_matching_ledger_entries():
    import tempfile
    rel = _load_relocate()
    with tempfile.TemporaryDirectory() as tmp:
        ledger = os.path.join(tmp, 'created-links')
        with open(ledger, 'w') as f:
            f.write('/home/me/.zshrc -> /old/env/.zshrc\n')
            f.write('/home/me/.vimrc -> /elsewhere/.vimrc\n')

        changed = rel.rewrite_ledger(ledger, [('/old/env', '/new/env')])
        eq_(1, changed)
        with open(ledger) as f:
            eq_(['/home/me/.zshrc -> /new/env/.zshrc',
                 '/home/me/.vimrc -> /elsewhere/.vimrc'],
                f.read().splitlines())


# END: dot-relocate
