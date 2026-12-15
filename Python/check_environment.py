"""Check the PC environment; this does not open a physical COM port."""

import argparse
import platform
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gui", action="store_true", help="Also test a Tk window")
    args = parser.parse_args(argv)
    failures = []
    print(f"Python: {platform.python_version()} ({platform.architecture()[0]})")
    print(f"Interpreter: {sys.executable}")
    if sys.version_info[:2] != (3, 13):
        failures.append("Python 3.13 is required for this project.")
    if sys.prefix == sys.base_prefix:
        failures.append("Use the project's .venv interpreter.")

    try:
        import tkinter as tk

        print(f"Tkinter: Tcl {tk.Tcl().call('info', 'patchlevel')}")
        if args.gui:
            window = tk.Tk()
            window.title("STM32 PC environment - Tkinter OK")
            tk.Label(window, text="Python 3.13 / Tkinter OK", padx=30, pady=25).pack()
            window.after(1500, window.destroy)
            window.mainloop()
            print("Tkinter window: PASS")
    except Exception as exc:
        failures.append(f"Tkinter: {exc}")

    try:
        import serial
        from uart_communication import available_ports, check_software_loopback

        print(f"pyserial: {serial.__version__}")
        check_software_loopback()
        print("Software serial loopback: PASS (115200, 8N1, LF)")
        ports = available_ports()
        if ports:
            print("Detected COM ports (not opened):")
            for device, description in ports:
                print(f"  {device}: {description}")
        else:
            print("Detected COM ports: none")
    except Exception as exc:
        failures.append(f"Serial: {exc}")

    print("Physical STM32 UART communication: NOT TESTED")
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PC environment: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
