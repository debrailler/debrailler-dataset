"""Deprecated command name for the v0.1 Commons add-on downloader."""
import sys

from . import download_commons72


def main(argv=None):
    print('download_optional is deprecated. Use debrailler_dataset.download_commons72 '
          'with the v0.1 commons72.jsonl catalog. The 48-source manifest is retired.', file=sys.stderr)
    return download_commons72.main(argv)


if __name__ == '__main__':
    raise SystemExit(main())
