# license (SPDX): GPL-2.0-only
#
# authors:
# - Bob Dröge (University of Groningen)

from __future__ import annotations

import difflib
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from typing import Annotated, NoReturn

import typer
from rich import print as rich_print
from rich.markup import escape

import eessi
from eessi.cli.help import help_callback

app = typer.Typer()

# URL to fetch the EESSI software metadata from
EESSI_API_METADATA_SOFTWARE_JSON = 'https://www.eessi.io/api_data/data/eessi_api_metadata_software.json'

# URL prefix for the available software pages in the EESSI documentation
EESSI_DOCS_SOFTWARE_PAGE_URL = 'https://www.eessi.io/docs/available_software/detail/'

CACHE_DIR_NAME = 'eessi-cli'
CACHE_FILE_NAME = 'eessi_api_metadata_software.json'

# keep cached metadata for at most 12h, after which we try to fetch fresh data
CACHE_TTL_SECONDS = 12 * 60 * 60

# canonical display order for the human-readable CPU family and GPU vendor names,
# same order as on https://www.eessi.io/docs/available_software/
CPU_FAMILY_ORDER = ['AMD', 'Intel', 'Arm', 'RISC-V']
GPU_VENDOR_ORDER = ['AMD', 'NVIDIA']


def report_error(msg, exit_code: int = 1) -> NoReturn:
    """
    Report error and exit with specified non-zero exit code
    """
    rich_print(f"[bold red]{msg}", file=sys.stderr)
    if exit_code <= 0:
        raise ValueError(f"Exit code should be positive non-zero integer, got {exit_code}")
    sys.exit(exit_code)


def cache_dir() -> str:
    """
    Path to local cache directory, respecting $XDG_CACHE_HOME
    """
    xdg_cache_home = os.environ.get('XDG_CACHE_HOME')
    if xdg_cache_home:
        return os.path.join(xdg_cache_home, CACHE_DIR_NAME)
    return os.path.join(os.path.expanduser('~'), '.cache', CACHE_DIR_NAME)


def cache_file() -> str:
    """
    Path to local cache file for the EESSI software metadata
    """
    return os.path.join(cache_dir(), CACHE_FILE_NAME)


def fetch_metadata(url: str = EESSI_API_METADATA_SOFTWARE_JSON, timeout: int = 30) -> dict:
    """
    Fetch EESSI software metadata from given URL, and parse it as JSON
    """
    req = urllib.request.Request(url, headers={'User-Agent': f'eessi-cli/{eessi.__version__}'})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.load(response)


def read_cached_metadata(path: str):
    """
    Return (data, mtime) if a readable cached copy exists at given path, or (None, None) otherwise
    """
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return (None, None)
    try:
        with open(path, 'r') as fp:
            return (json.load(fp), mtime)
    except (OSError, json.JSONDecodeError):
        return (None, None)


def write_cached_metadata(data: dict, path: str):
    """
    Cache given EESSI software metadata at given path (best effort)
    """
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as fp:
            json.dump(data, fp)
    except OSError:
        # if we can't write to the cache location, just carry on with the data in memory
        ...


def load_metadata() -> dict:
    """
    Load EESSI software metadata, using a local temporary cache if available
    """
    path = cache_file()
    cached_data, cached_mtime = read_cached_metadata(path)

    if cached_data is not None and cached_mtime is not None \
            and (time.time() - cached_mtime) <= CACHE_TTL_SECONDS:
        # cached copy is fresh enough
        return cached_data

    try:
        data = fetch_metadata()
    except (OSError, ValueError) as err:
        if cached_data is not None:
            rich_print(
                f":warning: Could not fetch {EESSI_API_METADATA_SOFTWARE_JSON} ({err}). "
                f"Falling back to cached metadata from {time.ctime(cached_mtime)}."
            )
            return cached_data
        report_error(
            f"Failed to fetch {EESSI_API_METADATA_SOFTWARE_JSON}: {err}. "
            f"As an alternative, you can download the file manually and point "
            f"'eessi search' to it with the --metadata-file option."
        )

    write_cached_metadata(data, path)
    return data


def load_metadata_from_file(path: str) -> dict:
    """
    Load EESSI software metadata from a local JSON file at the given path
    """
    try:
        with open(path, 'r') as fp:
            data = json.load(fp)
    except OSError as err:
        report_error(f"Failed to read metadata file {path}: {err}")
    except json.JSONDecodeError as err:
        report_error(f"Failed to parse metadata file {path} as JSON: {err}")
    if not isinstance(data, dict) or not isinstance(data.get('software'), dict):
        report_error(
            f"Metadata file {path} does not look like the EESSI software metadata JSON file "
            f"(expected a JSON object with a 'software' key)"
        )
    return data


def get_eessi_version(version_entry: dict) -> str | None:
    """
    Determine the EESSI version for a given software version entry,
    based on the EESSI module in its list of required modules
    """
    for module in version_entry.get('required_modules', []):
        if module.get('module_name') == 'EESSI':
            return module.get('module_version')
    return None


def group_by_eessi_version(entry: dict) -> dict:
    """
    Group full module names for all versions of the given software by EESSI version
    """
    by_eessi_version = {}
    for version_entry in entry.get('versions', []):
        eessi_version = get_eessi_version(version_entry)
        module_name = version_entry.get('module', {}).get('full_module_name')
        if eessi_version and module_name:
            by_eessi_version.setdefault(eessi_version, set()).add(module_name)
    return by_eessi_version


def get_eessi_versions(metadata: dict) -> list[str]:
    """
    Get sorted list of EESSI versions known from the metadata
    """
    versions = set(metadata.get('architectures_map', {}).keys())
    for entry in metadata.get('software', {}).values():
        for version_entry in entry.get('versions', []):
            eessi_version = get_eessi_version(version_entry)
            if eessi_version:
                versions.add(eessi_version)
    return sorted(versions)


def map_cpu_arch_to_family(arch: str) -> str | None:
    """
    Map a single CPU architecture target (e.g. 'x86_64/amd/zen4', 'aarch64/a64fx')
    to a human-readable CPU family name (e.g. 'AMD', 'Arm'), or None if it should
    not be listed (e.g. 'x86_64/generic'); other architecture families
    (e.g. 'pppc64le') are returned as-is
    """
    parts = arch.split('/')
    arch_family = parts[0]
    if arch_family == 'x86_64':
        return {'amd': 'AMD', 'intel': 'Intel'}.get(parts[1] if len(parts) > 1 else '')
    if arch_family == 'aarch64':
        return 'Arm'
    if arch_family == 'riscv64':
        return 'RISC-V'
    return arch_family


def get_cpu_arch_families(entry: dict) -> list[str]:
    """
    Get the human-readable CPU family names (e.g. AMD, Intel, Arm, RISC-V)
    the given software is available on, based on the 'cpu_arch' in its version entries
    """
    families = set()
    for version_entry in entry.get('versions', []):
        for arch in version_entry.get('cpu_arch', []):
            if arch:
                family = map_cpu_arch_to_family(arch)
                if family is not None:
                    families.add(family)
    ordered = [name for name in CPU_FAMILY_ORDER if name in families]
    # families without a canonical position (e.g. new architectures) follow, in sorted order
    return ordered + sorted(families - set(ordered))


def get_gpu_module_names(entry: dict) -> set[str]:
    """
    Get full module names of all GPU-enabled versions of the given software,
    based on the 'gpu_arch' in its version entries
    """
    gpu_modules = set()
    for version_entry in entry.get('versions', []):
        if version_entry.get('gpu_arch'):
            module_name = version_entry.get('module', {}).get('full_module_name')
            if module_name:
                gpu_modules.add(module_name)
    return gpu_modules


def map_gpu_target_to_vendor(target: str) -> str | None:
    """
    Map a single GPU target (e.g. 'nvidia/cc80', 'amd/gfx908') to a
    human-readable GPU vendor name (e.g. 'NVIDIA', 'AMD'), or None if unknown
    """
    return {'nvidia': 'NVIDIA', 'amd': 'AMD'}.get(target.split('/')[0])


def get_gpu_vendors(entry: dict) -> list[str]:
    """
    Get the human-readable GPU vendor names (e.g. NVIDIA, AMD) the given
    software supports, based on the 'gpu_arch' in its version entries
    """
    vendors = set()
    for version_entry in entry.get('versions', []):
        for targets in version_entry.get('gpu_arch', {}).values():
            for target in targets:
                vendor = map_gpu_target_to_vendor(target)
                if vendor is not None:
                    vendors.add(vendor)
    return [name for name in GPU_VENDOR_ORDER if name in vendors]


def software_docs_url(sw_name: str) -> str:
    """
    URL of the available software page in the EESSI documentation for the given software
    """
    return f"{EESSI_DOCS_SOFTWARE_PAGE_URL}{urllib.parse.quote(sw_name)}/"


def search_software(metadata: dict, name: str):
    """
    Search metadata for a software with exact (case-insensitive) name match.
    Returns (name, entry) if found, or (None, None) otherwise.
    """
    for sw_name, entry in metadata.get('software', {}).items():
        if sw_name.lower() == name.lower():
            return (sw_name, entry)
    return (None, None)


def get_matching_software_names(metadata: dict, name: str, max_matches: int = 10) -> list[str]:
    """
    Get names of software to suggest for a name that has no exact match:
    names containing the given name (case-insensitive substring match),
    plus similar names in case of a typo (e.g. 'GROMACS' for 'GROMACSS')
    """
    sw_names = list(metadata.get('software', {}))
    lower_to_name = {sw_name.lower(): sw_name for sw_name in sw_names}
    lower_name = name.lower()
    matches = [sw_name for sw_name in sw_names if lower_name in sw_name.lower()]
    similar = difflib.get_close_matches(lower_name, lower_to_name, n=max_matches, cutoff=0.8)
    matches += [lower_to_name[sw_name] for sw_name in similar]
    return sorted(set(matches))[:max_matches]


def shorten_description(description: str, max_length: int = 200) -> str:
    """
    Flatten description to a single line, and shorten it at a word boundary
    if it is longer than the given max length
    """
    description = ' '.join(description.split())
    if len(description) > max_length:
        description = description[:max_length].rsplit(' ', 1)[0].rstrip() + '...'
    return description


def print_software_overview(sw_name: str, entry: dict, all_eessi_versions: list[str]):
    """
    Print overview of EESSI versions that contain the given software, with all its versions
    """
    by_eessi_version = group_by_eessi_version(entry)
    found_versions = sorted(by_eessi_version)
    total = sum(len(modules) for modules in by_eessi_version.values())
    gpu_modules = get_gpu_module_names(entry)

    rich_print(
        f"Found [bold]{escape(sw_name)}[/bold] in {len(found_versions)} of "
        f"{len(all_eessi_versions)} EESSI versions ({total} module versions):"
    )

    description = shorten_description(entry.get('description') or '')
    if description:
        rich_print(f"  [dim]{escape(description)}[/dim]")

    homepage = entry.get('homepage')
    if homepage:
        rich_print(f"  Homepage: {escape(homepage)}")

    rich_print(f"  More details: {escape(software_docs_url(sw_name))}")

    cpu_arch_families = get_cpu_arch_families(entry)
    if cpu_arch_families:
        rich_print(f"  Supported CPU families: {escape(', '.join(cpu_arch_families))}")

    gpu_vendors = get_gpu_vendors(entry)
    if gpu_vendors:
        rich_print(f"  Supported GPU families: {escape(', '.join(gpu_vendors))}")

    rich_print('')
    for eessi_version in found_versions:
        modules = sorted(by_eessi_version[eessi_version])
        n = len(modules)
        rich_print(f"  [bold]EESSI/{escape(eessi_version)}[/bold] ({n} version{'s' if n != 1 else ''}):")
        for module in modules:
            marker = ' (GPU)' if module in gpu_modules else ''
            rich_print(f"    - {escape(module)}{marker}")

    missing = [v for v in all_eessi_versions if v not in by_eessi_version]
    if missing:
        rich_print(f"  [yellow]Not available in EESSI version(s): {escape(', '.join(missing))}[/yellow]")


@app.command()
def search(
    name: Annotated[str, typer.Argument(help="Name of the software to look for")],
    help: bool = typer.Option(
        None,  # default value
        "-h",
        "--help",
        help="Show this message and exit.",
        callback=help_callback,
        is_eager=True,
    ),
    metadata_file: Annotated[str, typer.Option(
        help="Path to a local EESSI software metadata JSON file, instead of fetching it from the internet"
    )] = '',
):
    """
    Search for software in EESSI versions
    """
    if not name:
        report_error("Name of the software to look for is not specified, which is required!")

    rich_print(f":magnifying_glass_tilted_right: Searching EESSI software stack for '{name}'...")

    if metadata_file:
        metadata = load_metadata_from_file(metadata_file)
    else:
        metadata = load_metadata()

    sw_name, entry = search_software(metadata, name)
    if sw_name is None or entry is None:
        msg = f"Software with name '{name}' not found in the EESSI software stack."
        matches = get_matching_software_names(metadata, name)
        if matches:
            msg += f"\nDid you mean one of: {', '.join(matches)}?"
        report_error(msg)

    print_software_overview(sw_name, entry, get_eessi_versions(metadata))
