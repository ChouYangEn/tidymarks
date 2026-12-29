"""Bookmark import strategies. See base.py for the canonical format and interfaces.

Importing this package registers every adapter. To add a browser or file format,
create a module that registers a subclass and add it to _ADAPTERS below.
"""
import importlib
import logging

from .base import (BookmarkRecord, BrowserSource, Env, FileFormat, ImportFormatError,  # noqa: F401
                   Profile, SourceReadError, decode_bytes, detect_format, discover_all,
                   find_profile, formats, get_source, normalize, normalize_all, parse_file,
                   read_profile, register_format, register_source, sources)

_ADAPTERS = ("file_formats", "chromium", "gecko", "duckduckgo")
_log = logging.getLogger(__name__)

for _m in _ADAPTERS:
    try:
        importlib.import_module(f"{__name__}.{_m}")
    except Exception:   # a broken adapter must not take the whole importer down
        _log.exception("bookmark adapter %s failed to load", _m)
