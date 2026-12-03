"""One-command launcher for the Recap-Videos Burmese Recap Studio web server."""

from __future__ import annotations

import uvicorn

from web.config import HOST, PORT


def main() -> None:
    print(f"Starting Recap-Videos Studio on http://{HOST}:{PORT}")
    print("Press Ctrl+C to stop.")
    uvicorn.run("web.app:app", host=HOST, port=PORT, reload=False)


if __name__ == "__main__":
    main()
