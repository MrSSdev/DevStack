"""Carry one stdio byte stream over two anonymous pipes supplied by the CI fixture."""
import os
import threading


def copy(source, destination):
    try:
        while block := os.read(source, 65536):
            pending = memoryview(block)
            while pending:
                pending = pending[os.write(destination, pending):]
    except BrokenPipeError:
        pass
    finally:
        os.close(destination)


if __name__ == '__main__':
    # Both descriptors come from the immutable fixture configuration. The relay
    # cannot create a connection, accept a command, or select a different task.
    import sys

    reply, request = (int(value) for value in sys.argv[1:])
    sender = threading.Thread(target=copy, args=(0, request), daemon=True)
    sender.start()
    copy(reply, 1)
