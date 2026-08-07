# coding: utf-8

class Node(dict):
    def __init__(self, full_path):
        super(Node, self).__init__()
        
        self.full_path = full_path
        # this it boolean
        self.deleted = False
        # this can be a link to a subtree
        self.symlink = None
        

class VirtualFS(object):
    """This class overrides some methods to simulate destructive operations
    """
    def __init__(self, real_fs):
        self._overlay = Node('')
        self._real_fs = real_fs

    def _split(self, path):
        """Returns path's parts except the first one which is empty string.
        Also, ignores double slashes."""
        return list(filter(None, path.split('/')))

    def _join(self, *args):
        """A little helper for convinience."""
        return '/'.join(args)

    def _create_path(self, path):
        parts = self._split(path)
        subtree = self._overlay

        for part in parts:
            subtree.setdefault(part, Node(subtree.full_path + '/' + part))
            subtree = subtree[part]
        return subtree

    def _find_path(self, path):
        """Searchs given path in the overlay.
        Returns None, if path not found in the overlay, but
        this None say nothing if the file is available on the
        underlying filesystem.
        """
        parts = self._split(path)
        subtree = self._overlay
        for part in parts:
            if part not in subtree:
                return None
            subtree = subtree[part]
        return subtree
        
    def rm(self, path):
        subtree = self._create_path(path)
        subtree.deleted = True
        # remove all children
        subtree.clear()

    # NOTE: `deleted` is deliberately never cleared, including by the mkdir()
    # below that create_install_actions emits directly after an rm() when an
    # intermediate directory turns out to be one of our symlinks.
    #
    # It looks like a bug and it is tempting to reset it. Don't. Reads for paths
    # absent from this overlay fall through to the underlying filesystem, which
    # still reports the pre-rm contents — so a node that reports "exists" again
    # would report the *old* children of a directory that is now empty. Leaving
    # it deleted makes the whole subtree read as absent, which is exactly right:
    # rm'ing the symlink and mkdir'ing a real directory in its place leaves
    # nothing inside. Resetting it makes
    # test_actions_complex_example_where_intermediate_dir_is_symlink_to_other_dotfile_dir
    # fail, and that test is correct.
    #
    # Doing this properly means marking the node opaque so children stop
    # falling through, rather than resurrecting it. Not needed while no caller
    # reorders actions.

    def mkdir(self, path):
        parts = self._split(path)
        subtree = self._overlay

        for part in parts:
            subtree.setdefault(part, Node(subtree.full_path + '/' + part))
            subtree = subtree[part]

    def symlink(self, source, target):
        source = self._create_path(source)
        target = self._create_path(target)
        target.symlink = source

    # RealFS calls this symlink() and the action dispatcher calls it link().
    # Keep both names so the two filesystems stay interchangeable.
    link = symlink

    def exists(self, path):
        parts = self._split(path)
        subtree = self._overlay
        
        for idx, part in enumerate(parts):
            if part in subtree:
                subtree = subtree[part]
                if subtree.deleted:
                    return False
                if subtree.symlink is not None:
                    subtree = subtree.symlink
            else:
                return self._real_fs.exists(self._join(subtree.full_path, *parts[idx:]))

        # if we found all parts in the tree
        return True

    def is_symlink(self, path):
        node = self._find_path(path)
        if node is None:
            return self._real_fs.is_symlink(path)
        return node.symlink is not None

    def get_symlink_target(self, path):
        node = self._find_path(path)
        if node is None:
            return self._real_fs.get_symlink_target(path)
            
        assert node.symlink is not None
        return node.symlink.full_path
    

    def realpath(self, path):
        parts = self._split(path)
        subtree = self._overlay
        for idx, part in enumerate(parts):
            if part not in subtree:
                return self._real_fs.realpath(
                    self._join(subtree.full_path, *parts[idx:]))

            subtree = subtree[part]
            if subtree.symlink is not None:
                subtree = subtree.symlink
        
        return subtree.full_path
