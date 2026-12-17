"""Reusable PMC Supplementary Material attachment downloader."""

__version__ = "1.0.1"


def download(urls, output_dir="downloads", **options):
    """Download one or more article URLs; return a JSON-compatible result report.

    Options use CLI names with underscores, for example debug_port=2922,
    download_mode="range", verification_timeout=300, resume_inventory=True.
    """
    from .cli import build_parser, run
    values = [urls] if isinstance(urls, str) else list(urls)
    args = build_parser().parse_args([*values, "--output-dir", str(output_dir)])
    for key, value in options.items():
        if not hasattr(args, key):
            raise TypeError(f"Unknown download option: {key}")
        setattr(args, key, value)
    return run(args)
