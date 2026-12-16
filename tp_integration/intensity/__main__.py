"""Command line:

    python -m intensity run     aoi.geojson 2017 2025 --out out/aoi --prefix aoi
    python -m intensity prewarm district.geojson 2017 2025
    python -m intensity cells   aoi.geojson
"""
import argparse
import json

from . import service


def main():
    p = argparse.ArgumentParser(prog="intensity")
    p.add_argument("--settings", default="settings.toml")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="CSVs + map + summary for an AOI")
    r.add_argument("aoi"); r.add_argument("start", type=int); r.add_argument("end", type=int)
    r.add_argument("--out", default="out"); r.add_argument("--prefix", default="aoi")
    r.add_argument("--no-monthly", action="store_true")
    r.add_argument("--no-maps", action="store_true")

    w = sub.add_parser("prewarm", help="fill the cache for a region")
    w.add_argument("region"); w.add_argument("start", type=int); w.add_argument("end", type=int)

    c = sub.add_parser("cells", help="list the 1 km cells an AOI touches")
    c.add_argument("aoi")

    a = p.parse_args()
    service.init(a.settings, init_ee=a.cmd != "cells")
    if a.cmd == "run":
        res = service.run(a.aoi, a.start, a.end, out_dir=a.out, prefix=a.prefix,
                          include_monthly=not a.no_monthly, maps=not a.no_maps)
        print(json.dumps({"files": res["files"], "summary": res["summary"],
                          "change": res["change"]}, indent=2, default=str))
    elif a.cmd == "prewarm":
        print(service.prewarm(a.region, a.start, a.end))
    else:
        cells = service.cells_for(a.aoi)
        print(len(cells), "cells"); print(cells)


if __name__ == "__main__":
    main()
