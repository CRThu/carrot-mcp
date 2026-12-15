"""Carrot MCP Office Server"""

import sys
from importlib.metadata import version as pkg_version

from carrot_mcp_office._mcp import mcp
from carrot_mcp_office import excel  # noqa: F401
from carrot_mcp_office import word  # noqa: F401
from carrot_mcp_office.backup import list_versions, restore_version, backup_root, MAX_VERSIONS, MAX_AGE_DAYS
from carrot_mcp_office.convert import convert_legacy_file, format_lock_error


@mcp.tool()
def version() -> dict:
    """Get server version info and backup configuration.

    Returns:
        {status, name, version, backup}
    """
    return {
        "status": "ok",
        "name": "carrot-mcp-office",
        "version": pkg_version("carrot-mcp-office"),
        "backup": {
            "root": str(backup_root()),
            "max_versions": MAX_VERSIONS,
            "max_age_days": MAX_AGE_DAYS,
        },
    }


@mcp.tool()
def convert_legacy(path: str, output_path: str) -> dict:
    """Convert a legacy .doc or .xls file to .docx or .xlsx at an explicit output path.

    Read-only tools automatically convert .doc/.xls into a system temp cache directory
    without modifying the source directory. Use this tool when you need to edit a
    legacy .doc/.xls file: convert it to your chosen .docx/.xlsx path first, then
    edit the converted file.

    Args:
        path: Absolute path to the source .doc or .xls file.
        output_path: Explicit destination path ending with .docx (for .doc) or .xlsx (for .xls).
    """
    try:
        out = convert_legacy_file(path, output_path)
        return {
            "status": "ok",
            "source_path": path,
            "output_path": out,
        }
    except PermissionError as e:
        locked = e.filename or output_path
        return {"status": "error", "message": format_lock_error(locked, e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def backup_history(path: str) -> dict:
    """List all backup versions of a file.

    Args:
        path: Absolute path to the original file.
    """
    try:
        versions = list_versions(path)
        return {
            "status": "ok",
            "path": path,
            "versions": [
                {
                    "number": v.number,
                    "file": v.file,
                    "tool": v.tool,
                    "timestamp": v.timestamp,
                    "size": v.original_size,
                }
                for v in versions
            ],
            "count": len(versions),
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}


@mcp.tool()
def backup_restore(path: str, version: int) -> dict:
    """Restore a file to a specific backup version.

    Args:
        path: Absolute path to the original file.
        version: Version number to restore (see backup_history).
    """
    try:
        restore_version(path, version)
        return {"status": "ok", "path": path, "restored_version": version}
    except ValueError as e:
        return {"status": "error", "message": str(e)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


def main():
    print("carrot-mcp-office server ready", file=sys.stderr)
    mcp.run()


if __name__ == "__main__":
    main()
