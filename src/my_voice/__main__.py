"""`my-voice --config my-voice.toml`: one process, one app, one server per listener."""
import argparse
import asyncio
import contextlib
import logging
import signal

import uvicorn

from .app import create_app
from .config import load_config


class Server(uvicorn.Server):
    """Signals are handled once for all listeners, not by whichever server started last."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


async def serve(config):
    app = create_app(config)
    servers = [Server(uvicorn.Config(app, host=x.host, port=x.port, ssl_certfile=x.tls_cert,
                                     ssl_keyfile=x.tls_key, lifespan="off", ws_max_size=1024 * 1024))
               for x in config.listen]

    def stop():
        for s in servers:
            s.should_exit = True

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop)

    async def run(server):
        try:
            await server.serve()
        finally:
            stop()  # one listener failing takes the whole service down, visibly

    async with app.router.lifespan_context(app):
        await asyncio.gather(*(run(s) for s in servers))
    if not all(s.started for s in servers):
        raise SystemExit("my-voice: a listener failed to start")


def main():
    parser = argparse.ArgumentParser(prog="my-voice")
    parser.add_argument("--config", default="my-voice.toml")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(serve(load_config(args.config)))


if __name__ == "__main__":
    main()
