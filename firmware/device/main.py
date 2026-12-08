"""Start the board dashboard at boot and expose the same controls over USB."""

import machine  # ty: ignore[unresolved-import]  # Provided by MicroPython on the ESP32-C6.

from board import Board
from dashboard import serve

if __name__ == "__main__":
    cause = machine.reset_cause()
    causes = {
        machine.PWRON_RESET: "PWRON_RESET",
        machine.HARD_RESET: "HARD_RESET",
        machine.WDT_RESET: "WDT_RESET",
        machine.DEEPSLEEP_RESET: "DEEPSLEEP_RESET",
        machine.SOFT_RESET: "SOFT_RESET",
    }
    print(f"[boot] reset_cause={cause} ({causes.get(cause, 'unknown')})")

board = Board()

if __name__ == "__main__":
    try:
        serve(board)
    except KeyboardInterrupt:
        print("Dashboard stopped. Use board.tube, board.status(), or serve(board).")
