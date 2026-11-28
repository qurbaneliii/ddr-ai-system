from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

import pandas as pd
import plotly.express as px
import streamlit as st
from sqlalchemy import and_, exists, func, or_, select

from ddr_ai.analytics.trends import TrendObservation, compatible_parameter_trend
from ddr_ai.chat.multimodal import PlotContextError, load_plot_image_context
from ddr_ai.chat.service import answer_question
from ddr_ai.config import Settings
from ddr_ai.db.models import (
    Anomaly,
    ExtractedValue,
    IdentityMapping,
    Operation,
    Page,
    Plot,
    PlotPoint,
    ProcessingJob,
    Report,
    ReportSection,
    RetrievalChunk,
    SectionTableRow,
    SourceDocument,
    StoredAsset,
)
from ddr_ai.db.session import session_scope
from ddr_ai.nlp.providers import LexicalFallbackProvider, ProviderSelection, provider_status
from ddr_ai.services.anomaly_reviews import add_anomaly_review, review_history
from ddr_ai.services.asset_storage import (
    AssetIntegrityError,
    load_persisted_asset,
    render_stored_overlay,
)
from ddr_ai.services.uploads import (
    MAX_ARCHIVE_ENTRIES,
    MAX_ARCHIVE_EXPANDED_MIB,
    MAX_SUBMISSION_FILES,
    process_uploads,
)
from ddr_ai.ui.components import header, render_chat_message, render_plot_images

LOGGER = logging.getLogger(__name__)


def overview(database_url: str, settings: Settings) -> None:
    header("DDR Intelligence", "Daily drilling reports, operational activity and pressure evidence")
    st.caption(
        "Persistent PostgreSQL workspace" if settings.is_postgres else
        "Temporary SQLite snapshot · corpus browsing and evidence search"
    )
    with session_scope(database_url) as session:
        metrics = session.execute(select(
            select(func.count()).select_from(Report).scalar_subquery(),
            select(func.count(func.distinct(Report.wellbore))).scalar_subquery(),
            select(func.count()).select_from(Operation).scalar_subquery(),
            select(func.count()).select_from(Plot).scalar_subquery(),
        )).one()
        report_count, well_count, operation_count, plot_count = metrics
        exclusions = session.scalar(select(func.count()).select_from(Report)
                                    .where(Report.excluded_from_default_trends.is_(True))) or 0
        original_pdfs = session.scalar(select(func.count()).select_from(StoredAsset).where(
            StoredAsset.media_type == "application/pdf", StoredAsset.storage_status == "stored",
            StoredAsset.content_bytes.is_not(None),
        )) or 0
        coverage = session.execute(
            select(Report.wellbore, func.count(Report.id))
            .where(Report.wellbore.is_not(None))
            .group_by(Report.wellbore)
            .order_by(func.count(Report.id).desc()).limit(20)
        ).all()
    first, second = st.columns(2)
    with first:
        st.metric("Reports", f"{report_count:,}")
        st.metric("Operation rows", f"{operation_count:,}")
    with second:
        st.metric("DDR wellbores", f"{well_count:,}")
        st.metric("Pressure plots", f"{plot_count:,}")
    st.subheader("Evidence coverage")
    st.caption(f"{original_pdfs:,} original PDFs stored · {exclusions:,} reports excluded from default trends")
    if coverage:
        frame = pd.DataFrame(coverage, columns=["Wellbore", "Reports"])
        st.plotly_chart(px.bar(frame, x="Reports", y="Wellbore", orientation="h"), width="stretch")
    else:
        st.info("Report coverage will appear once documents are available.")


def reports(database_url: str) -> None:
    header("Report browser", "Stored text, sections, tables, operations, and provenance")
    with session_scope(database_url) as session:
        wellbores = list(
            session.scalars(select(Report.wellbore).distinct().order_by(Report.wellbore))
        )
    wellbores = [item for item in wellbores if item]
    if not wellbores:
        st.info("No reports are available.")
        return
    requested_source = st.session_state.pop("citation_file", None)
    requested_page = st.session_state.pop("citation_page", None)
    requested_report = st.session_state.pop("citation_report", None)
    if requested_source:
        st.session_state["report_search"] = requested_source
        st.session_state["report_well"] = None
        st.session_state["report_date_from"] = None
        st.session_state["report_date_to"] = None
    well_column, search_column = st.columns(2)
    with well_column:
        selected_well = st.selectbox(
            "Wellbore", [None, *wellbores], format_func=lambda value: value or "All wellbores",
            key="report_well",
        )
    with search_column:
        phrase = st.text_input("Search filename, summary or operation remark",
                               max_chars=120, key="report_search").strip().casefold()
    with st.expander("Report date filters"):
        start_column, end_column = st.columns(2)
        with start_column:
            date_from = st.date_input("From date", value=None, key="report_date_from")
        with end_column:
            date_to = st.date_input("To date", value=None, key="report_date_to")
    if date_from and date_to and date_from > date_to:
        st.warning("Choose an end date on or after the start date.")
        return
    filters = []
    if requested_report is not None:
        filters.append(Report.id == requested_report)
    if selected_well:
        filters.append(Report.wellbore == selected_well)
    if date_from:
        filters.append(Report.period_end >= datetime.combine(date_from, datetime.min.time()))
    if date_to and date_to < datetime.max.date():
        filters.append(Report.period_end < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    if phrase:
        filters.append(or_(
            func.lower(SourceDocument.file_name).contains(phrase, autoescape=True),
            func.lower(Report.summary_activities).contains(phrase, autoescape=True),
            exists().where(Operation.report_id == Report.id,
                           func.lower(Operation.remark).contains(phrase, autoescape=True)),
        ))
    filtered = select(Report.id, Report.period_end, SourceDocument.file_name).join(
        SourceDocument, SourceDocument.id == Report.source_document_id
    ).where(*filters)
    with session_scope(database_url) as session:
        count = session.scalar(select(func.count()).select_from(filtered.subquery())) or 0
        if not count:
            st.info("No reports match these filters.")
            return
        page_size = 75
        last_page = (count - 1) // page_size + 1
        st.caption(f"{count:,} matching reports")
        page = int(st.number_input("Results page", 1, last_page)) if last_page > 1 else 1
        choices = session.execute(filtered.order_by(
            Report.period_end.desc().nulls_last(), Report.id.desc()
        ).offset((page - 1) * page_size).limit(page_size)).all()
    if not choices:
        st.info("This page is empty. Refresh the report search.")
        return
    selected = st.selectbox(
        "Report",
        choices,
        format_func=lambda row: f"{row[1].date() if row[1] else 'Unknown date'} · {row[2]}",
    )
    with session_scope(database_url) as session:
        report = session.get(Report, selected[0])
        document = session.get(SourceDocument, report.source_document_id) if report else None
        pages = session.scalars(select(Page).where(
            Page.source_document_id == report.source_document_id
        ).order_by(Page.page_number)).all() if report else []
        try:
            original = load_persisted_asset(session, document.id) if document else None
        except AssetIntegrityError:
            original = None
            st.warning("Source bytes failed verification.")
        sections = list(
            session.scalars(
                select(ReportSection)
                .where(ReportSection.report_id == selected[0])
                .order_by(ReportSection.page_number)
            )
        )
        operations = list(
            session.scalars(
                select(Operation)
                .where(Operation.report_id == selected[0])
                .order_by(Operation.row_index)
            )
        )
        table_rows = list(
            session.scalars(
                select(SectionTableRow).where(SectionTableRow.report_id == selected[0]).limit(500)
            )
        )
    if report is None or document is None:
        st.warning("The selected report is unavailable.")
        return
    st.caption(f"{document.file_name} · SHA-256 {document.sha256[:16]}…")
    if original is not None:
        st.download_button("Download verified source PDF", original,
                           file_name=document.file_name, mime="application/pdf")
    else:
        st.caption("Original PDF bytes are unavailable. Stored evidence is shown below.")
    if any(item.extraction_method == "ocr" for item in pages):
        st.warning("This report includes OCR pages. Verify their extracted values against the source.")
    if pages:
        page_numbers = [item.page_number for item in pages]
        selected_page = st.selectbox(
            "Extracted source page", page_numbers,
            index=page_numbers.index(requested_page) if requested_page in page_numbers else 0,
            key=f"source-page-{report.id}-{requested_page}",
        )
        page_record = next(item for item in pages if item.page_number == selected_page)
        with st.expander(f"Source page {selected_page} · {page_record.extraction_method.upper()}",
                         expanded=requested_page is not None):
            st.text(page_record.raw_text or "No text was extracted on this page.")
    st.text(report.summary_activities or "No source activity summary was extracted.")
    for section in sections:
        with st.expander(f"Page {section.page_number} · {section.heading_raw}"):
            st.text(section.text or "No text extracted.")
    if operations:
        st.subheader("Operations")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "row": item.row_index,
                        "page": item.page_number,
                        "start": item.start_time_raw,
                        "end": item.end_time_raw,
                        "hours": item.duration_hours,
                        "activity": item.main_activity_normalized,
                        "source activity": item.main_activity_raw,
                        "classification": item.classification_method,
                        "state": item.state_normalized,
                        "remark": item.remark,
                    }
                    for item in operations
                ]
            ),
            hide_index=True,
            use_container_width=True,
        )
    if table_rows:
        with st.expander(f"Normalized optional-section table rows · {len(table_rows):,}"):
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "page": item.page_number,
                            "section": item.section_type,
                            "table": item.table_index,
                            "row": item.row_index,
                            "cells": item.raw_cells_json,
                        }
                        for item in table_rows
                    ]
                ),
                hide_index=True,
                use_container_width=True,
            )


def activities(database_url: str) -> None:
    header("Activities", "Recorded operational durations and source classifications")
    state = st.selectbox("Operation state", ["all", "fail", "ok"])
    filters = [Operation.state_normalized == state] if state != "all" else []
    with session_scope(database_url) as session:
        with st.expander("Wellbore and date filters"):
            well_names = session.scalars(select(Report.wellbore).where(
                Report.wellbore.is_not(None)
            ).distinct().order_by(Report.wellbore)).all()
            well = st.selectbox("Wellbore", [None, *well_names],
                                format_func=lambda value: value or "All wellbores")
            dates = st.date_input("Report date range", value=[])
        if well:
            filters.append(Report.wellbore == well)
        if dates:
            filters.append(Report.period_end >= datetime.combine(dates[0], datetime.min.time()))
            if len(dates) == 2:
                filters.append(Report.period_end <= datetime.combine(dates[1], datetime.max.time()))
        totals = session.execute(select(
            Operation.main_activity_normalized, func.sum(Operation.duration_hours),
            func.count(Operation.id), func.count(Operation.duration_hours),
        ).join(Report, Report.id == Operation.report_id).where(*filters)
            .group_by(Operation.main_activity_normalized)).all()
        count = sum(row[2] for row in totals)
        if not count:
            st.info("No operation rows match this state.")
            return
        page_size = 250
        page = int(st.number_input("Detail page", 1, (count - 1) // page_size + 1))
        rows = session.execute(
            select(
                Report.wellbore, Report.period_end, Operation.main_activity_raw,
                Operation.main_activity_normalized, Operation.sub_activity_normalized,
                Operation.duration_hours, Operation.state_normalized, Operation.remark,
                Operation.classification_method, Operation.classification_model_version,
            ).join(Report, Report.id == Operation.report_id).where(*filters)
            .order_by(Report.period_end.desc().nulls_last(), Operation.id.desc())
            .offset((page - 1) * page_size).limit(page_size)
        ).all()
    missing = count - sum(row[3] for row in totals)
    st.caption(f"{count:,} matching rows · {missing:,} without a recorded duration")
    chart = pd.DataFrame(totals, columns=["Activity", "Hours", "Rows", "Recorded durations"])
    st.plotly_chart(px.bar(chart, x="Activity", y="Hours"), width="stretch")
    st.dataframe(pd.DataFrame(rows, columns=[
        "Wellbore", "Report date", "Source activity", "Canonical activity", "Subactivity",
        "Hours", "State", "Source remark", "Classification method", "Model version",
    ]), hide_index=True, width="stretch", height=480)


def trends(database_url: str, reviewer: str | None = None) -> None:
    header("Trends and anomaly candidates", "Candidate-level signals requiring domain review")
    with st.expander("Cross-day parameter trend", expanded=False):
        with session_scope(database_url) as session:
            parameter_choices = list(
                session.scalars(
                    select(ExtractedValue.field_name)
                    .where(ExtractedValue.normalized_number.is_not(None))
                    .distinct()
                    .order_by(ExtractedValue.field_name)
                )
            )
        if not parameter_choices:
            st.info("No numeric extracted parameters are available.")
        else:
            parameter = st.selectbox("Parameter", parameter_choices, key="parameter-trend-field")
            with session_scope(database_url) as session:
                parameter_rows = session.execute(
                    select(
                        Report.wellbore,
                        Report.period_end,
                        Report.excluded_from_default_trends,
                        ExtractedValue.normalized_number,
                        ExtractedValue.unit_normalized,
                        SourceDocument.file_name,
                        ExtractedValue.page_number,
                    )
                    .select_from(ExtractedValue)
                    .join(Report, Report.source_document_id == ExtractedValue.source_document_id)
                    .join(SourceDocument, SourceDocument.id == ExtractedValue.source_document_id)
                    .where(ExtractedValue.field_name == parameter)
                    .order_by(Report.period_end)
                    .limit(20_000)
                ).all()
            wells = sorted({str(row[0]) for row in parameter_rows if row[0]})
            selected_well = st.selectbox("Wellbore", wells, key="parameter-trend-well")
            selected_dates = st.date_input("Report date range", value=[], key="parameter-trend-range")
            selected_rows = [
                row for row in parameter_rows if row[0] == selected_well
                and (not selected_dates or row[1] is not None
                     and row[1].date() >= selected_dates[0]
                     and (len(selected_dates) < 2 or row[1].date() <= selected_dates[1]))
            ]
            observations = [
                TrendObservation(
                    observed_at=row[1],
                    value=row[3],
                    unit=row[4],
                    included=not row[2],
                    exclusion_reason="data_quality_exclusion" if row[2] else None,
                )
                for row in selected_rows
            ]
            result = compatible_parameter_trend(observations)
            st.json(result)
            if result.get("applicable"):
                chart_rows = pd.DataFrame(
                    [
                        {"wellbore": row[0], "date": row[1], "value": row[3], "unit": row[4]}
                        for row in selected_rows
                        if row[1] is not None and row[3] is not None and not row[2]
                        and row[4] and row[4].strip().casefold() == result.get("unit")
                    ]
                )
                st.plotly_chart(
                    px.scatter(chart_rows, x="date", y="value", color="wellbore", labels={"value": f"Value ({result.get('unit')})"}),
                    use_container_width=True,
                )
            else:
                st.warning(str(result.get("reason")))
            st.caption(
                "Descriptive Theil-Sen/Spearman trend only; mixed or unknown units and "
                "data-quality-excluded reports are not combined."
            )
    with session_scope(database_url) as session:
        rows = session.execute(
            select(
                Anomaly,
                SourceDocument.file_name,
                Report.wellbore,
                Report.period_end,
                Operation.main_activity_normalized,
            )
            .outerjoin(SourceDocument, SourceDocument.id == Anomaly.source_document_id)
            .outerjoin(
                Operation,
                and_(
                    Anomaly.source_record_type == "operation",
                    Operation.id == Anomaly.source_record_id,
                ),
            )
            .outerjoin(Report, Report.id == Operation.report_id)
            .order_by(Anomaly.id.desc())
            .limit(5000)
        ).all()
    frame = pd.DataFrame(
        [
            {
                "id": anomaly.id,
                "wellbore": wellbore,
                "date": period_end,
                "activity": activity,
                "category": anomaly.category,
                "detector_type": anomaly.detector_type,
                "rule_or_model": anomaly.rule_or_model,
                "model_version": anomaly.model_version,
                "score": anomaly.score,
                "severity": anomaly.severity_heuristic,
                "confidence": anomaly.confidence,
                "validation_status": anomaly.validation_status,
                "domain_validated": anomaly.domain_validated,
                "source_record": f"{anomaly.source_record_type}:{anomaly.source_record_id}",
                "source_file": file_name,
                "explanation": anomaly.explanation,
                "evidence": anomaly.evidence_json,
            }
            for anomaly, file_name, wellbore, period_end, activity in rows
        ]
    )
    if frame.empty:
        st.info("No anomaly candidates are available.")
        return
    st.warning("Automated anomalies are candidates, not confirmed incidents.")
    filter_columns = st.columns(4)
    filtered = frame
    for column, field, label in (
        (filter_columns[0], "detector_type", "Detector"),
        (filter_columns[1], "severity", "Severity"),
        (filter_columns[2], "validation_status", "Review status"),
        (filter_columns[3], "category", "Category"),
    ):
        values = ["all", *sorted(str(item) for item in frame[field].dropna().unique())]
        selected = column.selectbox(label, values, key=f"anomaly-filter-{field}")
        if selected != "all":
            filtered = filtered[filtered[field].astype(str) == selected]
    detail_columns = st.columns(2)
    well_values = ["all", *sorted(str(item) for item in frame["wellbore"].dropna().unique())]
    activity_values = ["all", *sorted(str(item) for item in frame["activity"].dropna().unique())]
    selected_well = detail_columns[0].selectbox("Wellbore", well_values, key="anomaly-well")
    selected_activity = detail_columns[1].selectbox(
        "Activity", activity_values, key="anomaly-activity"
    )
    if selected_well != "all":
        filtered = filtered[filtered["wellbore"].astype(str) == selected_well]
    if selected_activity != "all":
        filtered = filtered[filtered["activity"].astype(str) == selected_activity]
    chart = filtered.groupby(["category", "severity"]).size().reset_index(name="count")
    st.plotly_chart(
        px.bar(chart, x="category", y="count", color="severity"), use_container_width=True
    )
    st.dataframe(filtered, hide_index=True, use_container_width=True, height=520)
    if filtered.empty:
        return
    selected_id = st.selectbox(
        "Candidate to review",
        [int(value) for value in filtered["id"].tolist()],
        format_func=lambda value: f"#{value} · {frame.loc[frame['id'] == value, 'category'].iloc[0]}",
    )
    with st.expander("Review history", expanded=False):
        if reviewer is not None:
            with st.form("anomaly-review-form", clear_on_submit=True):
                decision = st.selectbox(
                    "Decision", ["confirmed", "rejected", "needs_more_evidence"]
                )
                note = st.text_area("Note (optional)")
                submitted = st.form_submit_button("Save review", type="primary")
            if submitted:
                try:
                    with session_scope(database_url) as session:
                        add_anomaly_review(
                            session,
                            selected_id,
                            decision=decision,
                            reviewer=reviewer,
                            note=note,
                        )
                    st.success("Append-only anomaly review saved.")
                    st.rerun()
                except (ValueError, LookupError) as exc:
                    st.error(str(exc))
        with session_scope(database_url) as session:
            history = review_history(session, selected_id)
        if history:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "decision": item.decision,
                            "reviewer": item.reviewer,
                            "note": item.note,
                            "created_at": item.created_at,
                        }
                        for item in history
                    ]
                ),
                hide_index=True,
                use_container_width=True,
            )


def plots(database_url: str) -> None:
    header("Pressure plots", "Deterministic CV measurements, overlays, and unit boundaries")
    plot_type = st.radio(
        "Plot type", ["pressure_profile", "pressure_time"],
        format_func=lambda value: "Pressure profiles" if value == "pressure_profile" else "Pressure over time",
        horizontal=True,
    )
    with session_scope(database_url) as session:
        choices = list(
            session.scalars(
                select(Plot)
                .where(Plot.plot_type == plot_type)
                .order_by(Plot.plot_identifier)
            )
        )
    if not choices:
        st.info("No plots of this type are available.")
        return
    selection = st.selectbox(
        "Plot",
        choices,
        format_func=lambda item: f"{item.plot_identifier} · record {item.id}",
        key=f"plot-select-{plot_type}",
    )
    with session_scope(database_url) as session:
        row = session.execute(
            select(Plot, SourceDocument)
            .join(SourceDocument, SourceDocument.id == Plot.source_document_id)
            .where(Plot.id == selection.id)
        ).one()
        plot, document = row
        points = list(
            session.scalars(
                select(PlotPoint)
                .where(PlotPoint.plot_id == plot.id)
                .order_by(PlotPoint.point_index)
            )
        )
        try:
            source = load_persisted_asset(session, document.id)
        except AssetIntegrityError:
            source = None
            st.warning("Stored source bytes failed verification.")
    overlay = render_stored_overlay(source, plot, points) if source is not None and not plot.overlay_path else None
    render_plot_images(document.source_path, plot.overlay_path, source=source, overlay=overlay)
    calibrated = bool(plot.calibration_json.get("x") and plot.calibration_json.get("y"))
    st.caption(
        f"{len(points)} candidate markers · X unit {plot.x_unit or 'unknown'} · "
        f"Y unit {plot.y_unit or 'unknown'} · "
        f"{'Linear axis fit available' if calibrated else 'Numeric calibration unavailable'}"
    )
    st.caption("Check markers and reference bands against the source. Algorithm scores do not measure accuracy.")
    frame = pd.DataFrame(
        [
            {
                "series": point.series_identifier,
                "date": point.observed_date,
                "x": round(point.x_value, 1) if calibrated and point.x_value is not None else None,
                "y": round(point.y_value, 1) if calibrated and point.y_value is not None else None,
                "pixel x": round(point.pixel_x, 1),
                "pixel y": round(point.pixel_y, 1),
                "point": point.point_index,
                "band": point.band_classification,
                "candidate": point.anomaly_candidate,
            }
            for point in points
        ]
    )
    if plot_type == "pressure_time" and not frame.empty and calibrated:
        st.plotly_chart(
            px.scatter(frame, x="date", y="y", color="series",
                       labels={"y": "Pressure (unit unknown)", "date": "Estimated date"}),
            use_container_width=True,
        )
        st.warning(
            "The pressure-time unit is unknown. Values are estimates from the plotted axis."
        )
    st.dataframe(frame, hide_index=True, use_container_width=True)
    with st.expander("Calibration, provenance, and warnings"):
        st.json(
            {
                "source_file": document.file_name,
                "plot_bbox": plot.plot_bbox_json,
                "calibration": plot.calibration_json,
                "x_unit": plot.x_unit,
                "y_unit": plot.y_unit,
                "unit_status": plot.unit_status,
                "warnings": plot.warnings_json,
            }
        )


def mappings(database_url: str, reviewer: str | None = None) -> None:
    header("Identity mappings", "Reviewer-controlled links; numeric indices are never assumed")
    with session_scope(database_url) as session:
        rows = list(
            session.scalars(select(IdentityMapping).order_by(IdentityMapping.id.desc()).limit(500))
        )
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "source": f"{item.source_namespace}:{item.source_identifier}",
                    "target": f"{item.target_namespace}:{item.target_identifier}",
                    "status": item.mapping_status,
                    "evidence": item.evidence,
                    "reviewer": item.validated_by,
                }
                for item in rows
            ]
        ),
        hide_index=True,
        use_container_width=True,
    )
    if reviewer is None:
        st.caption("Mapping changes require an authorized reviewer.")
        return
    with st.form("verified-mapping"):
        source_namespace = st.text_input("Source namespace")
        source_identifier = st.text_input("Source identifier")
        target_namespace = st.text_input("Target namespace")
        target_identifier = st.text_input("Target identifier")
        evidence = st.text_area("Authoritative evidence")
        submitted = st.form_submit_button("Save verified mapping", type="primary")
    if submitted:
        values = [
            source_namespace,
            source_identifier,
            target_namespace,
            target_identifier,
            evidence,
        ]
        if not all(value.strip() for value in values):
            st.error("Every mapping field is required.")
        else:
            with session_scope(database_url) as session:
                session.add(
                    IdentityMapping(
                        source_namespace=source_namespace.strip(),
                        source_identifier=source_identifier.strip(),
                        target_namespace=target_namespace.strip(),
                        target_identifier=target_identifier.strip(),
                        mapping_status="verified",
                        mapping_source="human_review",
                        evidence=evidence.strip(),
                        confidence=1.0,
                        validation_status="validated",
                        validated_by=reviewer.strip(),
                    )
                )
            st.success("Verified mapping saved with reviewer evidence.")


def uploads(database_url: str, settings: Settings, reviewer: str | None = None) -> None:
    header("Upload and process", "Validate and process DDR PDFs, pressure images and ZIP archives")
    if reviewer is None:
        st.info("Uploads are available in an authorized private workspace.")
        return
    archive_limit = min(settings.max_upload_mb, int(st.get_option("server.maxUploadSize")))
    source_limit = min(archive_limit, settings.persistent_upload_limit_mb)
    st.caption(
        f"PDF or image · {source_limit} MiB per file. ZIP · {archive_limit} MiB compressed, "
        f"{source_limit} MiB per member, {MAX_ARCHIVE_ENTRIES} entries, "
        f"{MAX_ARCHIVE_EXPANDED_MIB} MiB expanded. "
        f"Submit up to {MAX_SUBMISSION_FILES} files and {archive_limit} MiB total."
    )
    st.caption(
        f"PDFs may contain up to {settings.max_pdf_pages} pages. "
        "Images may be PNG, JPEG or TIFF and must include pressure_profile or pressure_time in the filename."
    )
    if not settings.is_postgres:
        st.warning("Temporary SQLite workspace. Uploads may disappear after a restart.")
    elif settings.asset_storage_backend.casefold().strip() != "database":
        st.warning("Extracted records persist. This workspace retains source file metadata only.")
    with st.form("upload-and-process", clear_on_submit=True):
        documents = st.file_uploader(
            "PDFs and pressure images", type=["pdf", "png", "jpg", "jpeg", "tif", "tiff"],
            accept_multiple_files=True, max_upload_size=source_limit,
        )
        archives = st.file_uploader("ZIP archives", type=["zip"], accept_multiple_files=True,
                                    max_upload_size=archive_limit)
        submitted = st.form_submit_button("Validate and process", type="primary")
    if submitted and not (documents or archives):
        st.warning("Select a file to process.")
    elif submitted:
        with st.status("Validating and processing", expanded=True) as status:
            progress = st.progress(0)
            results = process_uploads(
                [*documents, *archives], database_url=database_url, settings=settings,
                archive_limit_mib=archive_limit, source_limit_mib=source_limit,
                on_progress=lambda fraction: progress.progress(fraction),
            )
            labels = {"complete": "Completed", "skipped_unchanged": "Duplicate",
                      "partial": "Partially completed", "failed": "Failed"}
            st.dataframe(pd.DataFrame(results).replace({"status": labels}), hide_index=True)
            all_success = all(row["status"] in {"complete", "skipped_unchanged"} for row in results)
            status.update(label="Processing finished" if all_success else "Check processing results",
                          state="complete" if all_success else "error")
    with session_scope(database_url) as session:
        jobs = session.execute(
            select(ProcessingJob.status, ProcessingJob.job_type, ProcessingJob.duration_seconds)
            .order_by(ProcessingJob.id.desc())
            .limit(20)
        ).all()
    st.subheader("Recent processing jobs")
    st.dataframe(pd.DataFrame(jobs, columns=["status", "job", "seconds"]), hide_index=True)


def chat(
    database_url: str, settings: Settings, selection: ProviderSelection, *, audit_query: bool = False,
) -> None:
    header(
        "Grounded chatbot", "Deterministic SQL/text/plot facts with optional OpenAI verbalization"
    )
    status = provider_status(settings, selection=selection)
    with session_scope(database_url) as session:
        chunk_count = session.scalar(select(func.count(RetrievalChunk.id))) or 0
        source_types = session.scalar(select(func.count(func.distinct(RetrievalChunk.source_type)))) or 0
    st.info(
        f"Answers use the processed DDR corpus. Retrieval index: {chunk_count:,} bounded chunks "
        f"across {source_types} source types."
    )
    st.caption(
        "Examples: drilling problems across the corpus · cementing reports · top-drive failures · "
        "drilling-fluid properties · completed and planned activities for 15/9-F-14"
    )
    st.caption(
        f"Provider: {status['active_label']}"
        + (f" · model {status['model']}" if status.get("model") else "")
    )
    if status.get("fallback_reason"):
        st.info(f"Deterministic fallback is active: {status['fallback_reason']}")
    col_language, col_clear = st.columns([3, 1])
    with col_language:
        language = st.selectbox("Answer language", ["Auto", "Azərbaycan dili", "English"])
    with col_clear:
        if st.button("Clear chat"):
            st.session_state.chat_history = []
            st.rerun()
    with session_scope(database_url) as session:
        plot_choices = list(
            session.execute(
                select(Plot.id, Plot.plot_identifier, Plot.plot_type).order_by(
                    Plot.plot_type, Plot.plot_identifier
                )
            )
        )
    selected_plot = st.selectbox(
        "Optional plot context",
        [None, *plot_choices],
        format_func=lambda item: "No plot selected"
        if item is None
        else f"{item[1]} · {item[2]}",
    )
    allow_external = False
    if status.get("model") and (selected_plot is None or status.get("vlm_enabled")):
        allow_external = st.checkbox(
            "Send this question and the selected image to OpenAI"
            if selected_plot else "Send this question and retrieved excerpts to OpenAI",
            key=f"chat-external-permission-{st.session_state.question_count}",
            help="Your permission applies to the next question and resets after submission.",
        )
    image_selection = "source"
    plot_context = None
    if selected_plot is not None:
        image_selection = st.radio(
            "Image", ["source", "overlay"], horizontal=True, key="chat-plot-image-selection"
        )
        try:
            with session_scope(database_url) as session:
                plot_context = load_plot_image_context(
                    session,
                    int(selected_plot[0]),
                    selection=image_selection,
                    max_image_mb=settings.openai_vlm_max_image_mb,
                    max_pixels=settings.openai_vlm_max_pixels,
                )
            st.image(
                plot_context.image_bytes,
                caption=f"{plot_context.plot_identifier} · {image_selection}",
                width="stretch",
            )
            st.caption(
                f"{plot_context.plot_type} · {plot_context.point_count} points · "
                f"unit status {plot_context.unit_status} · "
                f"VLM {'enabled' if status.get('vlm_enabled') else 'deterministic fallback'}"
            )
            if plot_context.warnings:
                with st.expander("Selected plot warnings"):
                    st.json(plot_context.warnings)
        except PlotContextError as exc:
            st.warning(str(exc))
    for index, message in enumerate(st.session_state.chat_history):
        render_chat_message(message, index)
    question = st.chat_input(
        "Ask about reports, activities, failures, summaries, or pressure plots"
    )
    if not question:
        return
    if len(question) > settings.max_question_chars:
        st.error(f"Question limit is {settings.max_question_chars:,} characters.")
        return
    if st.session_state.question_count >= settings.session_question_limit:
        st.error("This session reached its question limit. Clear chat or start a new session.")
        return
    elapsed = time.monotonic() - st.session_state.last_question_time
    if elapsed < settings.question_cooldown_seconds:
        st.warning("Please wait briefly before submitting another question.")
        return
    st.session_state.last_question_time = time.monotonic()
    st.session_state.question_count += 1
    conversation_context = [
        {"role": str(item.get("role", "")), "content": str(item.get("content", ""))}
        for item in st.session_state.chat_history[-4:]
        if item.get("role") in {"user", "assistant"} and item.get("content")
    ]
    st.session_state.chat_history.append({"role": "user", "content": question})
    try:
        with session_scope(database_url) as session:
            answer = answer_question(
                session,
                question,
                provider=selection.provider if allow_external and (
                    not selected_plot or plot_context is not None
                ) else LexicalFallbackProvider(
                    "External processing was not enabled for this question."
                ),
                language=language,
                history=conversation_context,
                plot_context=plot_context,
                audit_query=audit_query,
            )
        st.session_state.chat_history.append(
            {"role": "assistant", "content": answer.answer, **answer.to_dict()}
        )
    except Exception as exc:
        LOGGER.warning("Chat request failed (%s)", type(exc).__name__)
        st.session_state.chat_history.append(
            {
                "role": "assistant",
                "content": "The question could not be completed safely. Please try again.",
                "answer_type": "deterministic",
                "route": "error",
                "limitations": ["Detailed errors are available only in the server log."],
            }
        )
    st.session_state.chat_history = st.session_state.chat_history[-settings.max_chat_history :]
    st.rerun()


PAGES = {
    "Overview": overview,
    "Report browser": reports,
    "Activities": activities,
    "Trends & anomalies": trends,
    "Pressure plots": plots,
    "Identity mappings": mappings,
    "Upload & processing": uploads,
    "Chat": chat,
}
