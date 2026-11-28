from __future__ import annotations

import atexit
import logging
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory

import streamlit as st
from sqlalchemy import text

# Streamlit Community Cloud executes this nested entrypoint directly instead of
# installing the local package. Keep imports deterministic in both deployment
# and editable-install environments.
SOURCE_ROOT = Path(__file__).resolve().parent / "src"
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

from ddr_ai.build_info import collect_build_info
from ddr_ai.config import DEMO_DATABASE_URL, resolve_settings, streamlit_secret_overrides
from ddr_ai.db.bootstrap import DatabaseBootstrapError, prepare_runtime_database
from ddr_ai.db.session import dispose_engine, session_scope, upgrade_schema
from ddr_ai.nlp.providers import select_provider
from ddr_ai.ui.pages import PAGES

LOGGER = logging.getLogger(__name__)

st.set_page_config(page_title="DDR Intelligence", page_icon="⛏️", layout="wide")


@st.cache_resource
def public_snapshot_directory() -> TemporaryDirectory[str]:
    return TemporaryDirectory(prefix="ddr-public-", ignore_cleanup_errors=True)


@st.cache_resource
def initialize_database(configured_url: str, sqlite_demo: bool, public: bool) -> str:
    resolved_url = (
        prepare_runtime_database(
            configured_url,
            cloud_runtime=True,
            runtime_dir=Path(public_snapshot_directory().name) if public else None,
        )
        if sqlite_demo
        else configured_url
    )
    if sqlite_demo:
        upgrade_schema(resolved_url)
        if public:
            atexit.register(dispose_engine, resolved_url)
    else:
        with session_scope(resolved_url) as session:
            revision = session.scalar(text("SELECT version_num FROM alembic_version"))
            if revision != "0006":
                raise RuntimeError("Workspace schema needs an operator-managed Alembic upgrade.")
    return resolved_url


def _secret_values() -> dict[str, object]:
    try:
        return streamlit_secret_overrides(st.secrets)
    except Exception:
        return {}


def _workspace_reviewer(allowed_emails: str, claims: Mapping[str, object]) -> str | None:
    allowed = {email.strip().casefold() for email in allowed_emails.split(",") if email.strip()}
    email = claims.get("email")
    expires = claims.get("exp")
    if (
        isinstance(email, str) and email.casefold() in allowed
        and claims.get("email_verified") is True
        and isinstance(expires, int | float) and expires > time.time()
    ):
        return email.casefold()
    return None


def main() -> None:
    settings = resolve_settings(_secret_values())
    mode = settings.workspace_mode.casefold().strip()
    reviewer = None
    if mode == "private":
        claims = st.user.to_dict()
        if claims.get("is_logged_in") is not True:
            st.title("DDR Intelligence")
            st.info("Sign in with an approved workspace account.")
            if st.button("Sign in"):
                try:
                    st.login()
                except Exception as exc:
                    LOGGER.warning("Workspace sign-in unavailable (%s)", type(exc).__name__)
                    st.error("Sign-in is unavailable. Contact the workspace operator.")
            return
        reviewer = _workspace_reviewer(settings.workspace_allowed_emails, claims)
        if st.sidebar.button("Sign out"):
            st.logout()
        if reviewer is None:
            st.error("This account is outside the workspace access policy.")
            return
    elif mode != "public" or settings.is_postgres:
        st.error("Private workspace authorization is required for this database configuration.")
        return
    try:
        database_url = initialize_database(
            DEMO_DATABASE_URL if mode == "public" else settings.database_url,
            not settings.is_postgres,
            mode == "public",
        )
    except DatabaseBootstrapError:
        LOGGER.exception("Database bootstrap validation failed")
        st.error("The demo database failed validation. The application cannot query unsafe data.")
        st.stop()
    except Exception as exc:
        LOGGER.warning("Database initialization failed (%s)", type(exc).__name__)
        st.error("Database initialization failed. Review the server log and deployment settings.")
        st.stop()

    selection = select_provider(settings)
    st.session_state.setdefault("chat_history", [])
    st.session_state.setdefault("last_question_time", 0.0)
    st.session_state.setdefault("question_count", 0)

    st.sidebar.title("DDR Intelligence")
    if mode == "public":
        st.sidebar.caption("Public sample corpus · read-only")
    page_name = st.sidebar.radio("Workspace", list(PAGES), key="workspace_page")
    build = collect_build_info(database_url, settings, selection)
    with st.sidebar.expander("Build & runtime", expanded=False):
        for label, value in (
            ("Build", build.build_sha),
            ("App", build.app_version),
            ("Parser", build.parser_version),
            ("Database", f"{build.database_mode} / schema {build.database_revision}"),
            ("Seed", build.seed_version),
            ("Activity model", build.activity_model_version),
            ("Anomaly model", build.anomaly_model_version),
            ("Language model", f"{build.llm_mode} / {build.llm_model}"),
            ("Visual model", build.vlm_state),
        ):
            st.caption(f"{label}: {value}")
    page = PAGES[page_name]
    if page_name == "Overview":
        page(database_url, settings)
    elif page_name == "Upload & processing":
        page(database_url, settings, reviewer)
    elif page_name in {"Identity mappings", "Trends & anomalies"}:
        page(database_url, reviewer)
    elif page_name == "Chat":
        page(database_url, settings, selection, audit_query=reviewer is not None)
    else:
        page(database_url)


if __name__ == "__main__":
    main()
