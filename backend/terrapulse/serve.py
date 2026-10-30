"""python -m terrapulse.serve [--with-frontend]   Starts the API on the host/port from settings.toml."""
import argparse, uvicorn
from . import _projenv  # noqa
from .settings import load, SettingsError
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--with-frontend", action="store_true", help="also serve the built frontend (frontend/dist)"); a = ap.parse_args()
    try: S = load(overrides={"server": {"serve_frontend": True}} if a.with_frontend else None)
    except SettingsError as e: print(f"ERROR: {e}"); raise SystemExit(2)
    from .api import create_app
    print(f"TerraPulse API on http://{S.server.host}:{S.server.port}   (docs: /api/docs)   data: {S.data_dir}")
    uvicorn.run(create_app(S), host=S.server.host, port=int(S.server.port), log_level="info")
if __name__ == "__main__": main()
