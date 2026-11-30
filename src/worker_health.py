"""Container-local coordinator readiness; never calls an external model."""
import socket
from src.storage import Store
from src.leases import worker_status


def main():
    store = Store()
    status = worker_status(store)
    if store.settings.worker_mode == 'leased':
        assert any(row.get('host') == socket.gethostname() for row in status['workers'])
    else:
        assert status['ready']


if __name__ == '__main__':
    main()
