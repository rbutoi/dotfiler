import os
import os.path


class RealFS(object):
    def exists(self, path):
        return os.path.lexists(path)

    def is_symlink(self, path):
        return os.path.islink(path)

    def get_symlink_target(self, path):
        return os.readlink(path)

    def realpath(self, path):
        return os.path.realpath(path)

    def rm(self, path):
        # Tolerant of an already-absent path. The removal actions for dangling
        # links and the install actions are concatenated without deduplication
        # between them, so the same path can be removed twice; raising here
        # aborted the run midway and left the link ledger unwritten.
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass

    def mkdir(self, path):
        os.mkdir(path)

    def symlink(self, source, link_name):
        try:
            os.symlink(source, link_name)
        except OSError:
            print('CANT LINK: {1} -> {0}'.format(source, link_name))
            raise

    # The action dispatcher calls this link(); VirtualFS agrees on both names.
    link = symlink
