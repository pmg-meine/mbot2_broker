"""Framework entry point and process lifecycle."""

import argparse
import asyncio
import logging
import signal
from pathlib import Path

from simple_python_app.subcommand_application import SubcommandApplication

from . import __version__
from .broker import Broker
from .config import RESOURCES, Config
from .protocol import Fault, decode
from .school import AmbiguousRooms


async def run_broker(config: Config, open_dashboard: bool = False) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    try:
        loop.add_signal_handler(signal.SIGTERM, stop.set)
    except NotImplementedError:  # Windows console interrupt is handled by asyncio.run
        pass
    if open_dashboard:
        from .runtime import monitored_broker, open_link

        async with monitored_broker(config) as dashboard:
            if dashboard.monitor.dashboard_url and not await asyncio.to_thread(open_link, dashboard.link):
                logging.getLogger(__name__).error("Could not open the default browser")
            await stop.wait()
    else:
        async with Broker(config).running():
            await stop.wait()


class Application(SubcommandApplication):
    def __init__(self) -> None:
        super().__init__(
            application_name="mbot2-broker",
            version=__version__,
            shell_enabled=False,
            logging_config_filepath=RESOURCES / "logging.yaml",
            application_config_search_paths=[Path.cwd(), Path.home(), RESOURCES],
            application_config_search_filenames=["mbot2-broker_config.json"],
        )
        self.add_custom_init_stage_one(self.select_config)
        generate = self.add_subcommand(
            "config generate", "Print a JSON configuration template", "", self.generate
        )
        generate.parser.add_argument(
            "--school", action="store_true", help="Include demo schools (requires --tls-mode disabled)"
        )
        generate.parser.add_argument(
            "--tls-mode",
            choices=("development", "disabled"),
            default="development",
            help="Loopback development (default) or unencrypted trusted LAN (disabled)",
        )
        for name, help_text in (
            ("config validate", "Validate configuration and certificates"),
            ("run", "Start listeners"),
            ("gui", "Start the desktop application and teacher dashboard"),
        ):
            command = self.add_subcommand(name, help_text, "", self.execute)
            command.parser.set_defaults(serve=name != "config validate", gui=name == "gui")
            command.parser.add_argument("--room", metavar="SCHOOL/ROOM", help="Choose a locally matched room")
            if name == "run":
                command.parser.add_argument(
                    "--open-dashboard",
                    action="store_true",
                    help="Serve and open the teacher dashboard in the default browser",
                )
            command.parser.add_argument(
                "-c", "--config", default=argparse.SUPPRESS, help="Path to JSON configuration"
            )

    def select_config(self) -> None:
        assert self._args
        if self._args.handler == self.generate:
            filename = "trusted-lan.json" if self._args.tls_mode == "disabled" else "development.json"
            self._args.config = RESOURCES / ("school.json" if self._args.school else filename)
        elif not self._args.config:
            self._args.config = (
                self.find_file(self.application_config_search_paths, self.application_config_search_filenames)
                or RESOURCES / "development.json"
            )

    def generate(self, args: argparse.Namespace) -> int:
        if args.school and args.tls_mode != "disabled":
            self.logm.error("The synthetic school template requires --tls-mode disabled")
            return 2
        print(Path(args.config).read_text(), end="")
        return 0

    def execute(self, args: argparse.Namespace) -> int:
        try:
            if self.application_config is None:
                raise ValueError("Expected configuration object")
            # The framework's JSON loader accepts duplicate keys. Require a strict
            # round trip before trusting profile fields or generating school QRs.
            if self.application_config_filepath:
                try:
                    strict = decode(Path(self.application_config_filepath).read_text(encoding="utf-8"))
                except Fault:
                    raise ValueError("Expected strict UTF-8 JSON with unique keys") from None
                if strict != self.application_config:
                    raise ValueError("Configuration changed while reading")
            try:
                config = Config.parse(self.application_config, args.room)
            except AmbiguousRooms as ambiguity:
                if not args.gui:
                    raise
                try:
                    from .desktop import choose_room
                except ImportError:
                    raise ValueError("Room selection requires Tkinter or --room") from None
                choice = choose_room(ambiguity.rooms)
                if not choice:
                    return 2
                config = Config.parse(self.application_config, choice)
            if not args.serve:
                asyncio.run(config.check_advertisement())
        except (ValueError, OSError) as exc:
            self.logm.error("Invalid configuration: %s", exc)
            return 2
        if not args.serve:
            print(
                f"Valid configuration ({self.application_config_filepath}, TLS mode {config.mode}, {config.classroom_status}, {config.advertised})"
            )
            return 0
        logging.getLogger("mbot2_broker").setLevel(
            "DEBUG" if args.verbose else "WARNING" if args.quiet else config.level
        )
        if config.mode == "development":
            self.logm.warning(
                "Development only. Both listeners are plaintext loopback. The pairing URL is a placeholder."
            )
        if args.gui:
            try:
                from .desktop import launch
            except ImportError:
                self.logm.error("Desktop mode requires Python with Tkinter support")
                return 2
            return launch(config)
        asyncio.run(run_broker(config, args.open_dashboard))
        return 0


def main() -> int:
    return Application().start()
