from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from odup.error import VersionDetectionError
from odup.versioning import _read_master_version_number
from odup.versioning import build_upgrade_chain
from odup.versioning import normalize_version
from odup.versioning import parse_version
from odup.versioning import read_min_python_version


class TestReadReleasePy:
    def _write(self, base: Path, version: str, content: str) -> None:
        release_py = base / "src" / "odoo" / version / "odoo" / "release.py"
        release_py.parent.mkdir(parents=True, exist_ok=True)
        release_py.write_text(content, encoding="utf-8")

    def test_read_master_version_number(self, tmp_path: Path) -> None:
        self._write(tmp_path, "master", "version_info = (17, 0, 0, 'final', 0)\n")
        with patch("odup.versioning.SRC_ROOT", tmp_path / "src"):
            assert _read_master_version_number() == (17, 0)

    def test_read_master_version_number__missing_file(self, tmp_path: Path) -> None:
        with patch("odup.versioning.SRC_ROOT", tmp_path / "src"):
            with pytest.raises(VersionDetectionError):
                _read_master_version_number()

    def test_read_master_version_number_missing_pattern(self, tmp_path: Path) -> None:
        self._write(tmp_path, "master", "# no version info\n")
        with patch("odup.versioning.SRC_ROOT", tmp_path / "src"):
            with pytest.raises(VersionDetectionError):
                _read_master_version_number()

    @patch("odup.versioning.PYTHON_VERSIONS", {})
    def test_read_min_python_version(self, tmp_path: Path) -> None:
        self._write(tmp_path, "17.0", "MIN_PY_VERSION = (3, 10)\n")
        with patch("odup.versioning.SRC_ROOT", tmp_path / "src"):
            assert read_min_python_version("17.0") == "3.10"

    @patch("odup.versioning.PYTHON_VERSIONS", {})
    def test_read_min_python_version__missing_file(self, tmp_path: Path) -> None:
        with patch("odup.versioning.SRC_ROOT", tmp_path / "src"):
            with pytest.raises(VersionDetectionError):
                read_min_python_version("17.0")

    @patch("odup.versioning.PYTHON_VERSIONS", {})
    def test_read_min_python_version__missing_pattern(self, tmp_path: Path) -> None:
        self._write(tmp_path, "17.0", "# no MIN_PY_VERSION here\n")
        with patch("odup.versioning.SRC_ROOT", tmp_path / "src"):
            with pytest.raises(VersionDetectionError):
                read_min_python_version("17.0")


class TestBuildUpgradeChain:
    def _patch_master(self, major: int):
        return patch(
            "odup.versioning._read_master_version_number", return_value=(major, 0)
        )

    def test_single_major_step(self) -> None:
        with self._patch_master(20):
            assert build_upgrade_chain("16.0", "17.0") == ["17.0"]

    def test_multi_major_steps(self) -> None:
        with self._patch_master(20):
            assert build_upgrade_chain("16.0", "19.0") == ["17.0", "18.0", "19.0"]

    def test_saas_target_includes_major_first(self) -> None:
        with self._patch_master(20):
            assert build_upgrade_chain("16.0", "saas-19.2") == [
                "17.0",
                "18.0",
                "19.0",
                "saas-19.2",
            ]

    def test_saas_source_uses_its_major(self) -> None:
        with self._patch_master(20):
            assert build_upgrade_chain("saas-16.3", "19.0") == [
                "17.0",
                "18.0",
                "19.0",
            ]

    def test_master_target_includes_major_then_master(self) -> None:
        with self._patch_master(20):
            assert build_upgrade_chain("16.0", "master") == [
                "17.0",
                "18.0",
                "19.0",
                "20.0",
                "master",
            ]

    def test_same_version_returns_empty(self) -> None:
        assert build_upgrade_chain("16.0", "16.0") == []

    def test_same_major_different_minor(self) -> None:
        assert build_upgrade_chain("saas-16.1", "saas-16.3") == ["saas-16.3"]


class TestParseVersion:
    @pytest.mark.parametrize(
        ("version_str", "expected"),
        [
            ("master", "master"),
            ("17.0", "master"),
            ("17.1", "master"),
            ("16.2", "saas-16.2"),
            ("16.0", "16.0"),
            ("16", "16.0"),
            ("v16.1", "saas-16.1"),
        ],
    )
    def test_normalize_version_normalization(
        self, version_str: str, expected: str
    ) -> None:
        with patch("odup.versioning._read_master_version_number", return_value=(17, 0)):
            assert normalize_version(version_str) == expected

    def test_normalize_version_raises_on_no_digits(self) -> None:
        with patch("odup.versioning._read_master_version_number", return_value=(17, 0)):
            with pytest.raises(VersionDetectionError):
                normalize_version("unknown")

    @pytest.mark.parametrize(
        ("lower", "higher"),
        [
            ("13.0", "saas-20.1"),
            ("16.0", "saas-16.3"),
            ("saas-16.3", "17.0"),
            ("saas-16.1", "saas-16.3"),
        ],
    )
    def test_parse_version_orders_saas_folder_names(
        self, lower: str, higher: str
    ) -> None:
        assert parse_version(lower) < parse_version(higher)

    def test_parse_version_saas_dash_equals_tilde(self) -> None:
        assert parse_version("saas-20.1") == parse_version("saas~20.1")
