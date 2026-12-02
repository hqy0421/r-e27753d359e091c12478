import sys


def main():
    # `python -m claimtether impact ...` builds a correction impact report.
    # Every other invocation keeps the original workbench server behaviour.
    if len(sys.argv) > 1 and sys.argv[1] == "impact":
        from claimtether.correction import impact_cli

        raise SystemExit(impact_cli(sys.argv[2:]))
    from claimtether.web import main as serve

    serve()


if __name__ == "__main__":
    main()
