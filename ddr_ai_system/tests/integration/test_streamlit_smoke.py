from __future__ import annotations

import shutil
import time
from pathlib import Path

from streamlit.testing.v1 import AppTest

from ddr_ai.config import get_settings
from ddr_ai.db.session import dispose_all_engines


def configure_test_database(monkeypatch, tmp_path: Path) -> None:
    source = Path(__file__).resolve().parents[2] / "data" / "processed" / "ddr_ai.db"
    target = tmp_path / "streamlit.db"
    shutil.copy2(source, target)
    monkeypatch.setenv("DDR_DATABASE_URL", f"sqlite:///{target.as_posix()}")
    get_settings.cache_clear()
    dispose_all_engines()


def test_streamlit_app_starts_with_lexical_fallback(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "lexical")
    configure_test_database(monkeypatch, tmp_path)
    path = Path(__file__).resolve().parents[2] / "streamlit_app.py"
    app = AppTest.from_file(str(path), default_timeout=60).run()
    assert not app.exception
    assert app.title or app.markdown


def test_chat_history_survives_page_reruns(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "lexical")
    configure_test_database(monkeypatch, tmp_path)
    path = Path(__file__).resolve().parents[2] / "streamlit_app.py"
    app = AppTest.from_file(str(path), default_timeout=60).run()
    app.radio[0].set_value("Chat").run()
    app.session_state["chat_history"] = [
        {"role": "user", "content": "Persist this question"},
        {
            "role": "assistant",
            "content": "Persist this answer",
            "route": "test",
            "confidence": 1.0,
            "data_scope": "test fixture",
            "limitations": [],
            "evidence": [],
            "rows": [],
            "sql": None,
        },
    ]
    app.run()

    app.radio[0].set_value("Overview").run()
    app.radio[0].set_value("Chat").run()

    assert len(app.chat_message) == 2
    assert app.chat_message[0].name == "user"
    assert app.chat_message[0].markdown[0].value == "Persist this question"
    assert app.chat_message[1].name == "assistant"
    assert app.chat_message[1].markdown[0].value == "Persist this answer"


def test_failure_chat_renders_complete_table_and_csv_download(monkeypatch, tmp_path: Path) -> None:
    configure_test_database(monkeypatch, tmp_path)
    path = Path(__file__).resolve().parents[2] / "streamlit_app.py"
    app = AppTest.from_file(str(path), default_timeout=60).run()
    app.radio[0].set_value("Chat").run(timeout=60)
    app.chat_input[0].set_value(
        "Which wellbores had equipment failures, and what operational activities were being "
        "performed when those failures occurred? Include failure details, report dates, match "
        "confidence, and source references."
    ).run(timeout=60)

    assert not app.exception
    assert len(app.chat_message) == 2
    assert "244 populated equipment-failure records" in app.chat_message[-1].markdown[0].value
    assert app.dataframe[-1].value.shape == (244, 17)
    assert list(app.dataframe[-1].value.columns)[-3:] == [
        "source_file", "failure_page", "operation_page",
    ]
    assert [button.label for button in app.get("download_button")] == [
        "Download result CSV"
    ]


def test_public_workspace_has_no_upload_or_review_forms(monkeypatch, tmp_path: Path) -> None:
    configure_test_database(monkeypatch, tmp_path)
    path = Path(__file__).resolve().parents[2] / "streamlit_app.py"
    app = AppTest.from_file(str(path), default_timeout=60).run()
    for page in ("Upload & processing", "Identity mappings", "Trends & anomalies"):
        app.sidebar.radio[0].set_value(page).run()
        assert not app.exception
        assert not app.get("file_uploader")
        assert not any(button.label in {"Save review", "Save verified mapping"} for button in app.button)


def test_private_workspace_stops_before_database_for_anonymous_users(monkeypatch) -> None:
    monkeypatch.setenv("DDR_WORKSPACE_MODE", "private")
    monkeypatch.setenv("DDR_DATABASE_URL", "postgresql+psycopg://example.invalid/unreachable")
    path = Path(__file__).resolve().parents[2] / "streamlit_app.py"
    app = AppTest.from_file(str(path), default_timeout=60).run()
    assert not app.exception
    assert not app.sidebar.radio
    assert [button.label for button in app.button] == ["Sign in"]


def test_private_workspace_requires_verified_unexpired_allowlisted_identity(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DDR_WORKSPACE_MODE", "private")
    monkeypatch.setenv("DDR_WORKSPACE_ALLOWED_EMAILS", "reviewer@example.invalid")
    configure_test_database(monkeypatch, tmp_path)
    path = Path(__file__).resolve().parents[2] / "streamlit_app.py"
    claims = {
        "is_logged_in": True,
        "email": "reviewer@example.invalid",
        "email_verified": False,
        "exp": time.time() + 300,
    }
    app = AppTest.from_file(str(path), default_timeout=60)
    app.user.update(claims)
    app.run()
    assert app.error and not app.sidebar.radio

    app.user.update(email_verified=True)
    app.run()
    assert not app.exception
    app.sidebar.radio[0].set_value("Upload & processing").run()
    assert [element.proto.label for element in app.get("file_uploader")] == [
        "PDFs and pressure images", "ZIP archives",
    ]
