import json
import os
import time
import urllib.error

import pytest

import eessi.cli.search
from eessi.cli.search import (
    cache_dir,
    get_cpu_arch_families,
    get_eessi_version,
    get_eessi_versions,
    get_gpu_module_names,
    get_gpu_vendors,
    get_matching_software_names,
    group_by_eessi_version,
    load_metadata,
    load_metadata_from_file,
    map_cpu_arch_to_family,
    map_gpu_target_to_vendor,
    search_software,
    shorten_description,
    software_docs_url,
)


METADATA = {
    'architectures_map': {'2023.06': {}, '2025.06': {}},
    'software': {
        'GROMACS': {
            'description': 'Molecular dynamics simulation program',
            'homepage': 'https://www.gromacs.org',
            'versions': [
                {
                    'module': {'full_module_name': 'GROMACS/2024.4-foss-2023b'},
                    'cpu_arch': ['x86_64/amd/zen4', 'aarch64/neoverse_v1'],
                    'gpu_arch': {'x86_64/amd/zen4': ['nvidia/cc80', 'nvidia/cc90', 'amd/gfx908']},
                    'required_modules': [
                        {'module_name': 'EESSI', 'module_version': '2023.06'},
                        {'module_name': 'GCC', 'module_version': '13.2.0'},
                    ],
                },
                {
                    'module': {'full_module_name': 'GROMACS/2025.4-foss-2025b'},
                    'cpu_arch': ['x86_64/amd/zen5', 'x86_64/intel/sapphirerapids', 'aarch64/a64fx', 'riscv64/generic'],
                    'gpu_arch': {},
                    'required_modules': [
                        {'module_name': 'EESSI', 'module_version': '2025.06'},
                    ],
                },
            ],
        },
        'OpenMPI': {
            'description': 'MPI implementation',
            'homepage': 'https://www.open-mpi.org',
            'versions': [
                {
                    'module': {'full_module_name': 'OpenMPI/4.1.6-GCC-13.2.0'},
                    'cpu_arch': ['x86_64/generic'],
                    'required_modules': [
                        {'module_name': 'EESSI', 'module_version': '2023.06'},
                    ],
                },
            ],
        },
    },
}


def write_cached_metadata(data, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as fp:
        json.dump(data, fp)


def make_cache_stale(path):
    old_time = time.time() - 2 * eessi.cli.search.CACHE_TTL_SECONDS
    os.utime(path, (old_time, old_time))


def test_cache_dir(monkeypatch):
    """
    Tests for cache_dir
    """
    monkeypatch.setenv('XDG_CACHE_HOME', '/tmp/mycache')
    assert cache_dir() == os.path.join('/tmp/mycache', 'eessi-cli')

    monkeypatch.delenv('XDG_CACHE_HOME', raising=False)
    monkeypatch.setenv('HOME', '/home/test')
    assert cache_dir() == os.path.join('/home/test', '.cache', 'eessi-cli')


def test_map_cpu_arch_to_family():
    """
    Tests for map_cpu_arch_to_family
    """
    assert map_cpu_arch_to_family('x86_64/amd/zen4') == 'AMD'
    assert map_cpu_arch_to_family('x86_64/intel/sapphirerapids') == 'Intel'
    # x86_64/generic (and other x86_64 targets) are not listed
    assert map_cpu_arch_to_family('x86_64/generic') is None
    assert map_cpu_arch_to_family('x86_64') is None
    assert map_cpu_arch_to_family('aarch64/a64fx') == 'Arm'
    assert map_cpu_arch_to_family('aarch64/neoverse_v1') == 'Arm'
    assert map_cpu_arch_to_family('riscv64/generic') == 'RISC-V'
    # other architecture families are returned as-is
    assert map_cpu_arch_to_family('powerpc64le/generic') == 'powerpc64le'


def test_get_cpu_arch_families():
    """
    Tests for get_cpu_arch_families
    """
    # CPU arch targets are mapped to human-readable family names,
    # deduplicated over all versions and in canonical order
    assert get_cpu_arch_families(METADATA['software']['GROMACS']) == ['AMD', 'Intel', 'Arm', 'RISC-V']
    # x86_64/generic is ignored, so no families are left
    assert get_cpu_arch_families(METADATA['software']['OpenMPI']) == []

    # families without a canonical position (e.g. new architectures) are listed after them, in sorted order
    entry = {'versions': [{'cpu_arch': ['x86_64/amd/zen4', 'powerpc64le/generic']}]}
    assert get_cpu_arch_families(entry) == ['AMD', 'powerpc64le']

    # no cpu_arch info at all
    assert get_cpu_arch_families({'versions': [{}]}) == []
    # empty cpu_arch
    assert get_cpu_arch_families({'versions': [{'cpu_arch': []}]}) == []


def test_shorten_description():
    """
    Tests for shorten_description
    """
    # short descriptions are only flattened to a single line
    assert shorten_description('A  short\ndescription') == 'A short description'

    # a description exactly at the max length is not truncated
    assert shorten_description('x' * 200) == 'x' * 200

    # long descriptions are truncated at a word boundary, with '...' appended
    words = ' '.join(f'w{i:02d}' for i in range(70))
    assert shorten_description(words) == ' '.join(f'w{i:02d}' for i in range(50)) + '...'

    # a single word longer than the max length is cut at the max length
    assert shorten_description('x' * 250) == 'x' * 200 + '...'


def test_get_gpu_module_names():
    """
    Tests for get_gpu_module_names
    """
    # only versions with a non-empty gpu_arch are considered GPU-enabled
    assert get_gpu_module_names(METADATA['software']['GROMACS']) == {'GROMACS/2024.4-foss-2023b'}
    # no gpu_arch key at all
    assert get_gpu_module_names(METADATA['software']['OpenMPI']) == set()
    # empty gpu_arch
    assert get_gpu_module_names({'versions': [{'gpu_arch': {}}]}) == set()


def test_map_gpu_target_to_vendor():
    """
    Tests for map_gpu_target_to_vendor
    """
    assert map_gpu_target_to_vendor('nvidia/cc80') == 'NVIDIA'
    assert map_gpu_target_to_vendor('amd/gfx908') == 'AMD'
    # unknown vendors are not listed
    assert map_gpu_target_to_vendor('qualcomm/cc70') is None


def test_get_gpu_vendors():
    """
    Tests for get_gpu_vendors
    """
    assert get_gpu_vendors(METADATA['software']['GROMACS']) == ['AMD', 'NVIDIA']
    # no gpu_arch key at all
    assert get_gpu_vendors(METADATA['software']['OpenMPI']) == []
    # empty gpu_arch
    assert get_gpu_vendors({'versions': [{'gpu_arch': {}}]}) == []


def test_software_docs_url():
    """
    Tests for software_docs_url
    """
    assert software_docs_url('GROMACS') == 'https://www.eessi.io/docs/available_software/detail/GROMACS/'

    # names with dots or dashes are preserved as-is
    assert software_docs_url('Boost.MPI') == 'https://www.eessi.io/docs/available_software/detail/Boost.MPI/'
    assert software_docs_url('2decomp-fft') == 'https://www.eessi.io/docs/available_software/detail/2decomp-fft/'

    # special characters are quoted
    assert software_docs_url('Foo Bar') == 'https://www.eessi.io/docs/available_software/detail/Foo%20Bar/'


def test_get_eessi_version():
    """
    Tests for get_eessi_version
    """
    version_entry = {
        'required_modules': [
            {'module_name': 'GCC', 'module_version': '13.2.0'},
            {'module_name': 'EESSI', 'module_version': '2025.06'},
        ],
    }
    assert get_eessi_version(version_entry) == '2025.06'

    # no EESSI module in list of required modules
    assert get_eessi_version({'required_modules': []}) is None
    assert get_eessi_version({}) is None


def test_group_by_eessi_version():
    """
    Tests for group_by_eessi_version
    """
    res = group_by_eessi_version(METADATA['software']['GROMACS'])
    assert res == {
        '2023.06': {'GROMACS/2024.4-foss-2023b'},
        '2025.06': {'GROMACS/2025.4-foss-2025b'},
    }


def test_get_eessi_versions():
    """
    Tests for get_eessi_versions
    """
    assert get_eessi_versions(METADATA) == ['2023.06', '2025.06']

    # EESSI versions found in software entries but not in architectures_map are included as well
    metadata = {
        'architectures_map': {'2023.06': {}},
        'software': {
            'SomeSw': {
                'versions': [
                    {
                        'module': {'full_module_name': 'SomeSw/1.0'},
                        'required_modules': [{'module_name': 'EESSI', 'module_version': '2025.06'}],
                    },
                ],
            },
        },
    }
    assert get_eessi_versions(metadata) == ['2023.06', '2025.06']


def test_search_software():
    """
    Tests for search_software
    """
    sw_name, entry = search_software(METADATA, 'GROMACS')
    assert sw_name == 'GROMACS'
    assert entry == METADATA['software']['GROMACS']

    # name matching is case-insensitive
    sw_name, entry = search_software(METADATA, 'gromacs')
    assert sw_name == 'GROMACS'
    assert entry == METADATA['software']['GROMACS']

    # no exact match
    assert search_software(METADATA, 'nosuchsoftware') == (None, None)


def test_get_matching_software_names():
    """
    Tests for get_matching_software_names
    """
    assert get_matching_software_names(METADATA, 'gromacs') == ['GROMACS']
    assert get_matching_software_names(METADATA, 'MPI') == ['OpenMPI']
    assert get_matching_software_names(METADATA, 'nomatch') == []

    # typos are suggested too (case-insensitive)
    assert get_matching_software_names(METADATA, 'GROMACSS') == ['GROMACS']
    assert get_matching_software_names(METADATA, 'gromaks') == ['GROMACS']
    assert get_matching_software_names(METADATA, 'OpenMPl') == ['OpenMPI']


def test_load_metadata_fresh_cache(monkeypatch, tmp_path):
    """
    Tests for load_metadata with fresh cache, no fetching should take place
    """
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    cached = {'software': {'CachedSw': {'versions': []}}}
    write_cached_metadata(cached, eessi.cli.search.cache_file())

    def fail_fetch(*args, **kwargs):
        raise AssertionError('fetch_metadata should not have been called')

    monkeypatch.setattr(eessi.cli.search, 'fetch_metadata', fail_fetch)
    assert load_metadata() == cached


def test_load_metadata_stale_cache_fetches(monkeypatch, tmp_path):
    """
    Tests for load_metadata with stale cache, fresh data should be fetched and cached
    """
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    path = eessi.cli.search.cache_file()
    write_cached_metadata({'software': {}}, path)
    make_cache_stale(path)

    fresh = {'software': {'FreshSw': {'versions': []}}}
    monkeypatch.setattr(eessi.cli.search, 'fetch_metadata', lambda *args, **kwargs: fresh)
    assert load_metadata() == fresh

    # cache is updated with the fresh data
    with open(path) as fp:
        assert json.load(fp) == fresh


def test_load_metadata_fallback_stale_cache_on_fetch_failure(monkeypatch, tmp_path):
    """
    Tests for load_metadata falling back to stale cache if fetching fails
    """
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    cached = {'software': {'CachedSw': {'versions': []}}}
    path = eessi.cli.search.cache_file()
    write_cached_metadata(cached, path)
    make_cache_stale(path)

    def fail_fetch(*args, **kwargs):
        raise urllib.error.URLError('could not connect to server')

    monkeypatch.setattr(eessi.cli.search, 'fetch_metadata', fail_fetch)
    assert load_metadata() == cached


def test_load_metadata_error_without_cache_on_fetch_failure(monkeypatch, tmp_path, capsys):
    """
    Tests for load_metadata erroring out when there is no cache and fetching fails
    """
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))

    def fail_fetch(*args, **kwargs):
        raise urllib.error.URLError('could not connect to server')

    monkeypatch.setattr(eessi.cli.search, 'fetch_metadata', fail_fetch)
    with pytest.raises(SystemExit):
        load_metadata()

    # the error message points to the --metadata-file option as an alternative
    assert '--metadata-file' in capsys.readouterr().err


def test_load_metadata_from_file(tmp_path):
    """
    Tests for load_metadata_from_file
    """
    path = tmp_path / 'metadata.json'
    path.write_text(json.dumps(METADATA))
    assert load_metadata_from_file(str(path)) == METADATA

    # missing file
    with pytest.raises(SystemExit):
        load_metadata_from_file(str(tmp_path / 'nonexistent.json'))

    # invalid JSON
    bad_json = tmp_path / 'bad.json'
    bad_json.write_text('not valid JSON')
    with pytest.raises(SystemExit):
        load_metadata_from_file(str(bad_json))

    # JSON that is not an object
    not_object = tmp_path / 'not_object.json'
    not_object.write_text(json.dumps(['not', 'an', 'object']))
    with pytest.raises(SystemExit):
        load_metadata_from_file(str(not_object))

    # JSON object without a 'software' key
    no_software = tmp_path / 'no_software.json'
    no_software.write_text(json.dumps({'other': 'key'}))
    with pytest.raises(SystemExit):
        load_metadata_from_file(str(no_software))
