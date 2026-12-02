from __future__ import annotations

from unittest.mock import patch

import pytest

from odup.error import OdupError
from odup.workflows import duplicate_workflow


class TestDuplicateWorkflow:
    def test_rejects_pre_18_source(self) -> None:
        with patch("odup.workflows.infer_version", return_value="17.0"):
            with pytest.raises(OdupError, match="18.0 or later"):
                duplicate_workflow(
                    db_name="odup_demo",
                    models="res.partner",
                    factors="10",
                    sep=None,
                    debug=False,
                )

    def _run(self, version: str) -> list[str]:
        with (
            patch("odup.workflows.infer_version", return_value=version),
            patch(
                "odup.workflows.find_odoo_environment",
                return_value=("/venv", "/odoo-bin", "/addons"),
            ),
            patch("odup.workflows.drop_if_exists") as drop_mock,
            patch("odup.workflows.clone_database_from_template") as clone_mock,
            patch("odup.workflows.try_enable_fk_bypass", return_value=True) as fk_mock,
            patch("odup.workflows.run_odoo_command", return_value=0) as run_mock,
        ):
            outcome = duplicate_workflow(
                db_name="odup_demo",
                models="res.partner,account.move",
                factors="1000",
                sep=None,
                debug=False,
                extra_args=["--log-level=debug"],
            )

        assert outcome.exit_code == 0
        drop_mock.assert_called_once_with("odup_demo_duplicated")
        clone_mock.assert_called_once_with("odup_demo_duplicated", "odup_demo")
        fk_mock.assert_called_once_with("odup_demo_duplicated")
        return run_mock.call_args.args[2]

    def test_uses_populate_cli_on_18(self) -> None:
        args = self._run("18.0")
        assert args[0] == "populate"
        assert args[args.index("-d") + 1] == "odup_demo_duplicated"
        assert args[args.index("--models") + 1] == "res.partner,account.move"
        assert args[args.index("--factors") + 1] == "1000"
        assert "--log-level=debug" in args

    def test_uses_populate_cli_on_saas_19(self) -> None:
        args = self._run("saas-19.3")
        assert args[0] == "populate"

    def test_uses_duplicate_cli_on_20(self) -> None:
        args = self._run("20.0")
        assert args[0] == "duplicate"
        assert args[args.index("-d") + 1] == "odup_demo_duplicated"
        assert args[args.index("--models") + 1] == "res.partner,account.move"
        assert args[args.index("--factors") + 1] == "1000"

    def test_sep_is_forwarded(self) -> None:
        with (
            patch("odup.workflows.infer_version", return_value="20.0"),
            patch(
                "odup.workflows.find_odoo_environment",
                return_value=("/venv", "/odoo-bin", "/addons"),
            ),
            patch("odup.workflows.drop_if_exists"),
            patch("odup.workflows.clone_database_from_template"),
            patch("odup.workflows.try_enable_fk_bypass", return_value=True),
            patch("odup.workflows.run_odoo_command", return_value=0) as run_mock,
        ):
            duplicate_workflow(
                db_name="odup_demo",
                models="res.partner",
                factors="5",
                sep="__",
                debug=False,
            )
        args = run_mock.call_args.args[2]
        assert args[args.index("--sep") + 1] == "__"
