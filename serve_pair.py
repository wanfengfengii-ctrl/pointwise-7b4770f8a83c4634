import argparse
import signal
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from cashier.http import serve_cashier
from promises.http import serve_allocation


def interrupt(_signum, _frame):
    raise KeyboardInterrupt


def main(argv=None):
    parser = argparse.ArgumentParser(description="Start the two local matching-fund services")
    parser.add_argument("--host", choices=("127.0.0.1",), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8101)
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, interrupt)
    with TemporaryDirectory(prefix="qinghe-api-") as directory:
        root = Path(directory)
        with serve_cashier(root / "cashier.sqlite3", f"http://{args.host}:0") as cashier:
            cashier_url = f"http://{args.host}:{cashier.server_port}"
            with serve_allocation(root / "allocation.sqlite3", cashier_url, args.port) as allocation:
                cashier.peer_url = f"http://{args.host}:{allocation.server_port}"
                worker = Thread(target=cashier.serve_forever)
                worker.start()
                try:
                    print(f"Allocation {cashier.peer_url}; cashier {cashier_url}", flush=True)
                    allocation.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    cashier.shutdown()
                    worker.join()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
