#!/usr/bin/env python3
"""Stable launcher for the local ForMyDJ HTTP application."""

from app.http_api import Handler, choose_output_folder, main, static_file

__all__ = ["Handler", "choose_output_folder", "main", "static_file"]


if __name__ == "__main__":
    main()
