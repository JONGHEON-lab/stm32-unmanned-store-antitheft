"""STM32 administrator monitor. GUI by default; --console for UART terminal."""

import argparse
from datetime import datetime
import sys

import serial

from hx711_monitor import parse_raw_packet

from uart_communication import (
    BAUD_RATE,
    TEST_MESSAGE,
    available_ports,
    normalize_port,
    receive_lines,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--port", help="Windows COM port, for example COM3")
    mode.add_argument("--list-ports", action="store_true", help="List ports and exit")
    mode.add_argument("--check", action="store_true", help="Check the PC environment")
    parser.add_argument("--receive-only", action="store_true", help="Disable PC PING for diagnosis")
    parser.add_argument("--gui", action="store_true", help="Open GUI; with --check, test Tkinter")
    parser.add_argument("--console", action="store_true", help="Use the UART terminal instead of GUI")
    parser.add_argument("--preview", action="store_true", help="Preview GUI with labeled sample data; no COM connection")
    parser.add_argument("--duration", type=float, help="Receive for this many seconds")
    args = parser.parse_args()
    if args.duration is not None and (
        args.duration <= 0 or args.check or args.list_ports
    ):
        parser.error("--duration must be positive and used in receive mode")
    if args.check:
        if args.console or args.preview:
            parser.error("--check cannot be combined with --console or --preview")
        from check_environment import main as check_environment

        return check_environment(["--gui"] if args.gui else [])

    console_selected = (args.console or args.port or args.list_ports or
                        args.duration is not None or args.receive_only)
    if args.gui or args.preview or not console_selected:
        if console_selected:
            parser.error("GUI mode cannot be combined with console serial options")
        from admin_gui import launch_gui

        return launch_gui(preview=args.preview)

    ports = available_ports()
    if args.list_ports:
        for device, description in ports:
            print(f"{device}: {description}")
        if not ports:
            print("No COM ports detected. Connect the NUCLEO ST-LINK USB port.")
        return 0

    port_name = args.port
    if port_name is None:
        print("Available COM ports:")
        for device, description in ports:
            print(f"  {device}: {description}")
        if not ports:
            print("No COM ports detected. Connect NUCLEO and run again.")
            print("This does not mean the Python environment is broken.")
            return 2
        try:
            port_name = input("Enter the ST-LINK COM port (example COM3): ")
        except EOFError:
            print("No input available. Use: python main.py --port COM3", file=sys.stderr)
            return 2

    try:
        port_name = normalize_port(port_name)
    except ValueError as exc:
        parser.error(str(exc))

    link_mode = "receive only" if args.receive_only else "RAW + PING/PONG"
    print(f"Opening {port_name}: {BAUD_RATE} baud, 8N1, LF, {link_mode}.")
    print(f"Expected once per second: {TEST_MESSAGE}")
    print("CH1 RAW packets will also be shown; RAW counts are not grams.")
    print("PC PING disabled." if args.receive_only else "PC sends PING every 2 s; expect LINK PONG.")
    print("Press Ctrl+C to stop. No PAY is sent.")
    test_messages = 0
    pong_messages = 0

    def on_line(line: str) -> None:
        nonlocal test_messages, pong_messages
        stamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        try:
            sample = parse_raw_packet(line)
        except ValueError as exc:
            on_error(f"Invalid RAW packet: {exc}")
            return
        if sample is not None:
            if sample.read_ok:
                print(f"[{stamp}] CH{sample.channel} RAW={sample.raw} READ_OK=1", flush=True)
            else:
                print(f"[{stamp}] CH{sample.channel} RAW=INVALID READ_OK=0 (read failed)", flush=True)
        elif line == "PONG":
            pong_messages += 1
            print(f"[{stamp}] LINK PONG #{pong_messages}: PC -> STM32 -> PC", flush=True)
        elif line == TEST_MESSAGE:
            test_messages += 1
            print(f"[{stamp}] RX TEST #{test_messages}: {line}", flush=True)
        else:
            print(f"[{stamp}] RX OTHER: {line}", flush=True)

    def on_error(message: str) -> None:
        print(f"RX WARNING: {message}", file=sys.stderr, flush=True)

    try:
        received = receive_lines(port_name, on_line, on_error, args.duration, send_ping=not args.receive_only)
    except KeyboardInterrupt:
        print(f"Stopped. Matching test messages: {test_messages}")
        return 0
    except (serial.SerialException, OSError, ValueError) as exc:
        print(f"Serial error: {exc}", file=sys.stderr)
        print(
            "Check the USB connection and COM number. Close other serial monitors.",
            file=sys.stderr,
        )
        return 1
    print(f"Received complete lines: {received}; matching test messages: {test_messages}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
