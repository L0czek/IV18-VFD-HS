"""Start the board dashboard at boot and expose the same controls over USB."""

from board import Board
from dashboard import serve

board = Board()

if __name__ == "__main__":
    try:
        serve(board)
    except KeyboardInterrupt:
        print("Dashboard stopped. Use board.tube, board.status(), or serve(board).")
