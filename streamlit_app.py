from __future__ import annotations

import base64
import io
import json
import hashlib
import re
import uuid
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

# Padrão SETTA: tabelas responsivas ao total de registros exibidos nos filtros.
def _setta_table_height(data, requested=None):
    """Altura baseada nas linhas reais (DataFrame ou pandas.Styler)."""
    if isinstance(requested, str):
        return requested
    frame = getattr(data, "data", data)
    try:
        rows = len(frame)
    except (TypeError, ValueError, AttributeError):
        return requested if isinstance(requested, int) and requested >= 120 else None
    ceiling = max(120, requested) if isinstance(requested, int) and requested > 0 else 600
    return int(min(ceiling, max(120, 42 + 35 * (min(max(0, rows), 100) + 1))))


@st.fragment
def _render_stage1_pending_selection_live(
    editor_view: pd.DataFrame, table_cols: list[str], editor_rev: int
) -> pd.DataFrame:
    """Reexecuta apenas a grade e seu contador por mudança de checkbox.
    Salvar e excluir continuam exigindo ações manuais explícitas.
    """
    pending_editor = _setta_data_editor(
        editor_view[table_cols],
        use_container_width=True,
        hide_index=True,
        num_rows="fixed",
        key=f"pending_pre_notes_editor_{editor_rev}",
        disabled=[
            col
            for col in table_cols
            if col not in {
                "Selecionar",
                "recebedor",
                "data_pre_nota",
            }
        ],
        column_config={
            "Selecionar": st.column_config.CheckboxColumn(
                "SELECIONAR",
                width="small",
            ),
            "_flow_key": None,
            "data_pre_nota": st.column_config.DateColumn(
                "DATA DE RECEBIMENTO",
                format="DD/MM/YYYY",
            ),
            "numero_nf": "NF",
            "fornecedor": st.column_config.TextColumn(
                "FORNECEDOR",
                width="large",
            ),
            "recebedor": st.column_config.TextColumn(
                "RECEBEDOR",
                width="medium",
            ),
            "prioridade": "PRIORIDADE MRP",
        },
    )

    selected_count = int(
        pending_editor["Selecionar"].fillna(False).astype(bool).sum()
    )
    st.caption(f"SELECIONADAS: {selected_count} DE {len(editor_view)}")
    return pending_editor


def _setta_dataframe(data, *args, **kwargs):
    height = _setta_table_height(data, kwargs.get("height"))
    if height is None:
        kwargs.pop("height", None)
    else:
        kwargs["height"] = height
    return st.dataframe(data, *args, **kwargs)


def _setta_data_editor(data, *args, **kwargs):
    if kwargs.get("num_rows") != "dynamic":
        height = _setta_table_height(data, kwargs.get("height"))
        if height is None:
            kwargs.pop("height", None)
        else:
            kwargs["height"] = height
    return st.data_editor(data, *args, **kwargs)


from rapidfuzz import fuzz
from PIL import Image
from openpyxl import load_workbook

import db
import central_nfs_data as central_data
from nf_launch_validation import validar_lancamento_nf
from nf_exclusion_reconciliation import excluded_nfs_with_confirmed_launch
from nf_launch_deadline import acompanha_lancamento, inicio_valido_envio, prazo_lancamento, dias_atraso_uteis
from nf_email_notifications import preparar_cobrancas, montar_email_html, assunto_cobranca
from nf_email_delivery import acesso_teste_configurado, enviar_teste_contabilidade
from nf_prazo_dashboard import (
    indexar_historico_ocorrencias,
    indexar_dias_atraso_comprovados,
    aplicar_historico_na_consulta,
    aplicar_segunda_conferencia,
    cartoes_prazo_html,
)
from nf_batch_display import add_cte_links_to_batch_view
import nf_xml_library
import nf_avulsa
from nf_remessa_auxiliary import load_auxiliary_remessa
from nf_batch_integrity import validate_batch_selection, validate_zip_manifest, cte_reference_coverage
from supplier_import import validate_supplier_report
from nf_final_priority import apply_final_manual_priorities
import setta_shell
from nf_processor import (
    build_final_name,
    parse_operational_due_date,
    digits_only,
    extract_pdf_text,
    inspect_nf_pdf_identity,
    process_nf_pdf,
    supplier_dataframe,
    valid_cnpj,
    normalize_text,
    match_supplier,
)

ROOT = Path(__file__).parent
SUPPLIERS_FILE = ROOT / "data" / "fornecedores.csv"
LOGO_FILE = ROOT / "config" / "logo_setta.svg"
TZ = ZoneInfo("America/Sao_Paulo")

# Persistência operacional reativada para homologação integrada.
SAVE_NF_HISTORY = True
ENABLE_PENDING_REPORT = True
NFS_UI_BUILD = "setta-shell-20261007-E"

FAVICON_FILE = ROOT / "config" / "favicon_setta.b64"


# O motor DANFE é carregado somente quando a função XML/PDF é usada.
# Assim uma falha isolada no renderizador não derruba o app inteiro no startup.
def extract_danfe_metadata(raw_xml: bytes):
    from danfe_generator import extract_danfe_metadata as _impl
    return _impl(raw_xml)


def extract_nfe_processing_data(raw_xml: bytes):
    from danfe_generator import extract_nfe_processing_data as _impl
    return _impl(raw_xml)


def generate_danfe_pdf(raw_xml: bytes) -> bytes:
    from danfe_generator import generate_danfe_pdf as _impl
    return _impl(raw_xml)


def apply_operational_stamp(
    pdf_bytes: bytes,
    data_chegada,
    cr,
    desc_cr,
    natureza,
    recebido_por,
) -> bytes:
    from danfe_generator import apply_operational_stamp as _impl
    return _impl(
        pdf_bytes,
        data_chegada=data_chegada,
        cr=cr,
        desc_cr=desc_cr,
        natureza=natureza,
        recebido_por=recebido_por,
    )


def danfe_file_name(meta) -> str:
    from danfe_generator import danfe_file_name as _impl
    return _impl(meta)


def extract_cte_metadata(raw_xml: bytes):
    from cte_generator import extract_cte_metadata as _impl
    return _impl(raw_xml)


def generate_dacte_pdf(raw_xml: bytes) -> bytes:
    from cte_generator import generate_dacte_pdf as _impl
    return _impl(raw_xml)


def cte_output_name(meta, linked_nf_numbers, supplier_name: str = "") -> str:
    from cte_generator import cte_output_name as _impl
    return _impl(meta, linked_nf_numbers, supplier_name)


def cte_zip_safe_name(original: str, numero: str, transportadora: str,
                      nfs_vinculadas: list[str], chave: str = "",
                      supplier_name: str = "") -> str:
    from cte_generator import cte_zip_safe_name as _impl
    return _impl(original, numero, transportadora, nfs_vinculadas, chave,
                 supplier_name)


def cte_supplier_from_rows(cte: dict, rows: list[dict]) -> str:
    from cte_generator import cte_supplier_from_rows as _impl
    return _impl(cte, rows)


@st.cache_data(show_spinner=False, ttl=300, max_entries=2)
def _cached_global_visual_config():
    try:
        return central_data.load_visual_config()
    except Exception:
        return {}


_GLOBAL_VISUAL_CONFIG = _cached_global_visual_config()

def _global_page_icon():
    try:
        raw = central_data.favicon_bytes(_GLOBAL_VISUAL_CONFIG)
        if raw:
            image = Image.open(io.BytesIO(raw))
            image.load()
            return image
    except Exception:
        pass
    return "📄"

st.set_page_config(
    page_title="Controle de NFs | Setta",
    page_icon=_global_page_icon(),
    layout="wide",
    initial_sidebar_state="expanded",
)

SETTA_UI_CONFIG=setta_shell.build_ui_config({})

def _setta_sidebar_is_open() -> bool:
    return bool(st.session_state.get("_setta_sidebar_open", False))

def _setta_toggle_sidebar() -> None:
    st.session_state["_setta_sidebar_open"] = not _setta_sidebar_is_open()

def _setta_close_sidebar() -> None:
    st.session_state["_setta_sidebar_open"] = False

DEFAULT = {
    "title": "CONTROLE DE NOTAS FISCAIS",
    "subtitle": "NF-e • CT-e • MRP • ENVIO",
    "sidebar_title": "CONTROLE DE NFs",
    "sidebar_subtitle": "Automação do fluxo fiscal",
    "control_docs_label": "CONTROLE DE DOC.",
    "intro": "Envie os PDFs, valide as correspondências encontradas e somente depois gere os arquivos com o padrão definitivo.",
    "button_color": "#111111",
    "footer": "SETTA | Controle de Notas Fiscais",
    "favicon_data": "",
    "favicon_mime": "image/png",
}


def now_local() -> datetime:
    return datetime.now(TZ)


def is_cte_document_type(value: object) -> bool:
    """Reconhece CT-e mesmo quando o tipo vem como CT-e, CT E ou CTE."""
    compact = re.sub(r"[^A-Z0-9]", "", normalize_text(value))
    return compact.startswith("CTE")


def is_setta_party(name: object = "", cnpj: object = "") -> bool:
    """Aceita CT-e somente quando o tomador pertence ao grupo SETTA."""
    source = normalize_text(name)
    if "SETTA" in source:
        return True
    if "ASTEC" in source and (
        "ASSISTENCIA" in source
        or "TECNICA" in source
        or source.strip() == "ASTEC"
    ):
        return True
    # Mantém o CNPJ disponível para futura parametrização sem aceitar
    # automaticamente um documento apenas pelo número.
    _ = digits_only(cnpj)
    return False


def cte_pdf_tomador_scope(text: object) -> str:
    """Recorta somente a região do tomador em DACTEs recebidos em PDF."""
    normalized = normalize_text(text)
    markers = [
        "TOMADOR DO SERVICO",
        "TOMADOR DO SERVIÇO",
        "TOMADOR",
    ]
    start = -1
    marker_used = ""
    for marker in markers:
        pos = normalized.find(normalize_text(marker))
        if pos >= 0:
            start = pos
            marker_used = normalize_text(marker)
            break
    if start < 0:
        return ""

    start += len(marker_used)
    end_candidates = []
    for marker in [
        "COMPONENTES DO VALOR",
        "VALOR DA PRESTACAO",
        "INFORMACOES RELATIVAS",
        "DOCUMENTOS ORIGINARIOS",
        "OBSERVACOES",
    ]:
        pos = normalized.find(marker, start)
        if pos > start:
            end_candidates.append(pos)
    end = min(end_candidates) if end_candidates else min(len(normalized), start + 900)
    return normalized[start:end].strip()


def cte_pdf_tomador_is_setta(text: object) -> bool:
    scope = cte_pdf_tomador_scope(text)
    return bool(scope and is_setta_party(scope))


def cte_tomador_confirmed_setta(
    name: object,
    cnpj: object,
    linked_rows: list[dict] | None = None,
    scope: object = "",
) -> bool:
    """Confirma SETTA pelo nome ou pelo CNPJ do destinatário da NF vinculada."""
    if is_setta_party(name, cnpj) or is_setta_party(scope):
        return True

    tomador_cnpj = digits_only(cnpj)
    scope_text = str(scope or "")
    if not tomador_cnpj and scope_text:
        cnpj_match = re.search(
            r"\b\d{2}[\. ]?\d{3}[\. ]?\d{3}[/ ]?\d{4}[- ]?\d{2}\b",
            scope_text,
        )
        if cnpj_match:
            tomador_cnpj = digits_only(cnpj_match.group(0))

    if not tomador_cnpj:
        return False

    valid_setta_cnpjs = {
        digits_only(row.get("cnpj_destinatario"))
        for row in (linked_rows or [])
        if str(row.get("empresa_sigla") or "").upper().strip()
        in {"SEN", "SEE", "STA"}
        and digits_only(row.get("cnpj_destinatario"))
    }
    return tomador_cnpj in valid_setta_cnpjs


def dataframe_records_for_db(frame: pd.DataFrame) -> list[dict]:
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return []
    return json.loads(
        frame.to_json(
            orient="records",
            date_format="iso",
            force_ascii=False,
        )
    )


def load_default_logo():
    if not LOGO_FILE.exists():
        return "", "image/svg+xml"
    return base64.b64encode(LOGO_FILE.read_bytes()).decode(), "image/svg+xml"


def local_suppliers() -> pd.DataFrame:
    try:
        base = pd.read_csv(SUPPLIERS_FILE, dtype=str).fillna("")
    except Exception:
        base = pd.DataFrame()
    return supplier_dataframe(base)


@st.cache_data(ttl=300, show_spinner=False)
def _cached_db_config() -> dict:
    return db.load_config() if db.configured() else {}


@st.cache_data(ttl=600, show_spinner=False)
def _cached_db_suppliers() -> list[dict]:
    return db.load_suppliers() if db.configured() else []


@st.cache_data(ttl=30, show_spinner=False)
def _cached_db_pre_notes() -> list[dict]:
    return db.load_pre_notes() if db.configured() else []


@st.cache_data(ttl=60, show_spinner=False)
def _cached_db_mrp_load() -> dict:
    return db.load_mrp_load() if db.configured() else {}


@st.cache_data(ttl=15, show_spinner=False)
def _cached_db_process_records() -> list[dict]:
    return db.list_process_records() if db.configured() else []


@st.cache_data(ttl=30, show_spinner=False)
def _cached_materials_api_status() -> dict:
    return db.load_materials_api_status() if db.configured() else {}


@st.cache_data(ttl=30, show_spinner=False)
def _cached_db_excluded_documents() -> list[dict]:
    return db.list_excluded_documents() if db.configured() else []


def _invalidate_process_cache() -> None:
    try:
        _cached_db_process_records.clear()
    except Exception:
        pass


def _invalidate_pre_notes_cache() -> None:
    try:
        _cached_db_pre_notes.clear()
    except Exception:
        pass


def _invalidate_suppliers_cache() -> None:
    try:
        _cached_db_suppliers.clear()
    except Exception:
        pass


def _invalidate_mrp_cache() -> None:
    try:
        _cached_db_mrp_load.clear()
    except Exception:
        pass


def _invalidate_materials_status_cache() -> None:
    try:
        _cached_materials_api_status.clear()
    except Exception:
        pass


def _invalidate_excluded_cache() -> None:
    try:
        _cached_db_excluded_documents.clear()
    except Exception:
        pass


def _ensure_operational_reference_data() -> None:
    """Carrega bases grandes somente quando a área operacional realmente é aberta."""
    if not db.configured():
        return

    if not st.session_state.get("suppliers_db_loaded", False):
        remote_suppliers = _cached_db_suppliers()
        if remote_suppliers:
            st.session_state.suppliers = supplier_dataframe(
                pd.DataFrame(remote_suppliers)
            )
        st.session_state.suppliers_db_loaded = True

    if not st.session_state.get("excluded_nf_db_loaded", False):
        excluded_records = _cached_db_excluded_documents()
        st.session_state.excluded_nf_records = list(excluded_records or [])
        st.session_state.excluded_nf_numbers = {
            normalized_nf(item.get("numero_nf"))
            for item in (excluded_records or [])
            if normalized_nf(item.get("numero_nf"))
        }
        st.session_state.excluded_nf_db_loaded = True

    if SAVE_NF_HISTORY and not st.session_state.get(
        "pre_notes_db_loaded",
        False,
    ):
        remote_pre_notes = _cached_db_pre_notes()
        if remote_pre_notes:
            pre_frame = pd.DataFrame(remote_pre_notes)
            if "data_pre_nota" in pre_frame.columns:
                pre_frame["data_pre_nota"] = pd.to_datetime(
                    pre_frame["data_pre_nota"],
                    errors="coerce",
                ).dt.date
            st.session_state.pre_notes = pre_frame
        st.session_state.pre_notes_db_loaded = True

    if SAVE_NF_HISTORY and not st.session_state.get(
        "mrp_db_loaded",
        False,
    ):
        remote_mrp = _cached_db_mrp_load()
        if remote_mrp:
            detail = pd.DataFrame(remote_mrp.get("detalhe") or [])
            summary = pd.DataFrame(remote_mrp.get("resumo") or [])
            for frame in (detail, summary):
                for column in ("data_pre_nota", "data_cm"):
                    if column in frame.columns:
                        frame[column] = pd.to_datetime(
                            frame[column],
                            errors="coerce",
                        ).dt.date

            st.session_state.mrp_impact_detail = detail
            st.session_state.mrp_priority_summary = summary
            st.session_state.mrp_priority_files = tuple(
                remote_mrp.get("arquivos") or []
            )
            st.session_state.mrp_priority_stats = (
                remote_mrp.get("stats") or {}
            )

            if not summary.empty:
                high = summary[
                    summary["prioridade"]
                    .fillna("")
                    .astype(str)
                    .str.upper()
                    .eq("ALTA")
                ]
                st.session_state.priority_date_nf_keys = set(
                    high.get(
                        "data_nf",
                        pd.Series(dtype=str),
                    ).dropna().astype(str).tolist()
                )
                st.session_state.priority_nf_numbers = set(
                    high.get(
                        "numero_nf",
                        pd.Series(dtype=str),
                    ).dropna().astype(str).tolist()
                )
        st.session_state.mrp_db_loaded = True


def init():
    if "cfg" not in st.session_state:
        logo_data, logo_mime = load_default_logo()
        st.session_state.cfg = {**DEFAULT, "logo_data": logo_data, "logo_mime": logo_mime}
    if "suppliers" not in st.session_state:
        st.session_state.suppliers = local_suppliers()
    defaults = {
        "analysis": pd.DataFrame(),
        "pdfs": {},
        "zip_outputs": {},
        "prefilter_rejected": [],
        "prefilter_resolved": [],
        "prefilter_files": {},
        "prefilter_stats": {},
        "cte_links": [],
        "cte_auxiliary_remessas": {},
        "cte_rejected": [],
        "cte_outputs": {},
        "cte_ignored_count": 0,
        "cte_ignored_non_setta": [],
        "document_link_stats": {},
        "document_upload_cache": [],
        "document_reprocess_needed": False,
        "nf_stage2_search_started": False,
        "base_analysis_ready": False,
        "base_analysis_at": None,
        "base_analysis_missing_mrp": pd.DataFrame(),
        "excluded_flow_keys": set(),
        "excluded_nf_numbers": set(),
        "excluded_nf_records": [],
        "excluded_nf_db_loaded": False,
        "last_generation_audit": {},
        "nf_flow_stage": 1,
        "nf_selected_flow_keys": set(),
        "nf_stage2_batch_keys": set(),
        "nf_stage2_batch_snapshot": pd.DataFrame(),
        "nf_stage1_selection": None,
        "nf_stage1_selection_draft": None,
        "nf_stage1_selection_saved": False,
        "nf_documents_analyzed_signature": "",
        "nf_documents_current_signature": "",
        "_nf_stage1_editor_rev": 0,
        "document_ignored_items": [],
        "danfe_outputs": {},
        "danfe_results": [],
        "danfe_errors": [],
        "history": [],
        "current_test_manifest": [],
        "pre_notes": pd.DataFrame(),
        "priority_nf_numbers": set(),
        "priority_nf_keys": set(),
        "priority_nf_doc_keys": set(),
        "priority_date_nf_keys": set(),
        "mrp_priority_summary": pd.DataFrame(),
        "mrp_impact_detail": pd.DataFrame(),
        "mrp_import_preview_detail": pd.DataFrame(),
        "mrp_import_preview_summary": pd.DataFrame(),
        "mrp_priority_stats": {},
        "mrp_priority_files": (),
        "mrp_ignored_records": [],
        "pre_import_preview": pd.DataFrame(),
        "pre_import_invalid_count": 0,
        "pre_import_name": "",
        "supplier_import_preview": pd.DataFrame(),
        "supplier_import_stats": {},
        "supplier_import_conflicts": pd.DataFrame(),
        "supplier_import_name": "",
        "db_synced": False,
        "suppliers_db_loaded": False,
        "pre_notes_db_loaded": False,
        "mrp_db_loaded": False,
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)

    if db.configured() and not st.session_state.db_synced:
        try:
            # Startup leve: carrega somente configuração visual.
            # Pré-notas, MRP e a base grande de fornecedores ficam sob demanda.
            remote_cfg = _cached_db_config()
            if remote_cfg:
                st.session_state.cfg = {
                    **st.session_state.cfg,
                    **remote_cfg,
                }
            st.session_state.db_synced = True
        except Exception as exc:
            st.session_state.db_sync_error = str(exc)


init()

# Reinício controlado da homologação: notas enviadas, lote de arquivos,
# resultados intermediários e cargas MRP são zerados uma única vez após
# este deploy. Mantém a base de Pré-notas, fornecedores, usuários e
# configurações, que não fazem parte do reset solicitado.
_reset_marker = "_nf_mrp_operational_reset_20260919_v1"
if not st.session_state.get(_reset_marker):
    # O reset de homologação não pode mais apagar a carga MRP persistida:
    # a base de Materiais agora é sincronizada automaticamente pela API.
    st.session_state["analysis"] = pd.DataFrame()
    for _key in (
        "pdfs", "zip_outputs", "prefilter_stats", "prefilter_files",
        "danfe_outputs",
    ):
        st.session_state[_key] = {}
    for _key in (
        "prefilter_rejected", "prefilter_resolved", "danfe_results", "danfe_errors",
        "current_test_manifest",
    ):
        st.session_state[_key] = []

    # Também desmarca arquivos previamente enviados para que a análise não
    # reaproveite silenciosamente o lote anterior após atualizar a página.
    for _key in (
        "nf_hybrid_uploads", "danfe_xml_uploads",
        "mrp_materials", "mrp_entries",
        "treatment_editor", "_flash_mrp",
        "_flash_process", "_flash_nf",
    ):
        st.session_state.pop(_key, None)

    st.session_state[_reset_marker] = True

if not SAVE_NF_HISTORY:
    # Histórico oficial permanece vazio durante os testes.
    st.session_state.history = []

    # Limpa uma única vez qualquer base antiga de pré-notas carregada do banco.
    # Depois disso, novas cargas ficam somente na sessão para permitir os testes.
    _pre_test_reset_key = "_pre_notes_test_reset_20260918_v1"
    if not st.session_state.get(_pre_test_reset_key):
        st.session_state.pre_notes = pd.DataFrame()
        st.session_state.pre_import_preview = pd.DataFrame()
        st.session_state.pre_import_invalid_count = 0
        st.session_state.pre_import_name = ""
        st.session_state[_pre_test_reset_key] = True

cfg = st.session_state.cfg
_global_logo = str(_GLOBAL_VISUAL_CONFIG.get("logo_data") or "").strip()
if _global_logo:
    cfg["logo_data"] = _global_logo
    cfg["logo_mime"] = str(_GLOBAL_VISUAL_CONFIG.get("logo_mime") or "image/png")
_global_favicon = str(_GLOBAL_VISUAL_CONFIG.get("favicon_data") or "").strip()
if _global_favicon:
    cfg["favicon_data"] = _global_favicon
    cfg["favicon_mime"] = str(_GLOBAL_VISUAL_CONFIG.get("favicon_mime") or "image/png")
cfg["button_color"] = "#111111"
st.session_state.cfg = cfg


color = str(cfg.get("button_color") or "#111111").upper()
if not re.fullmatch(r"#[0-9A-F]{6}", color):
    color = "#111111"


def logo_html() -> str:
    data = cfg.get("logo_data", "")
    mime = cfg.get("logo_mime", "image/svg+xml")
    return f'<img src="data:{mime};base64,{data}" alt="Logo">' if data else '<b class="fallback">SETTA</b>'


def section_band(
    kicker: str,
    title: str,
    note: str = "",
) -> None:
    note_html = (
        f'<div class="section-band-note">{note}</div>'
        if str(note or "").strip()
        else ""
    )
    st.markdown(
        f"""
        <div class="section-band">
            <div class="section-band-kicker">{kicker}</div>
            <div class="section-band-title">{title}</div>
            {note_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def empty_state(message: str) -> None:
    st.markdown(
        f'<div class="setta-empty-state">{message}</div>',
        unsafe_allow_html=True,
    )


st.markdown(
    """
<style id="nfs-component-style">
div[data-testid="stElementContainer"]:has(#nfs-component-style){
  display:none!important;
  height:0!important;
  min-height:0!important;
  margin:0!important;
  padding:0!important;
}
.section-title{
  margin:0 0 1rem!important;
  color:#0f172a!important;
  font-size:1.28rem!important;
  font-weight:900!important;
  letter-spacing:-.02em!important;
  text-transform:uppercase!important;
}
.api-status-head{
  display:flex!important;
  justify-content:space-between!important;
  align-items:center!important;
  gap:1rem!important;
  flex-wrap:wrap!important;
  margin-bottom:.8rem!important;
}
.api-status-name{font-size:.92rem!important;font-weight:900!important;color:#111827!important;text-transform:uppercase!important}
.api-status-filter{margin-top:.18rem!important;font-size:.7rem!important;color:#64748b!important;font-weight:700!important;text-transform:uppercase!important;letter-spacing:.025em!important}
.api-status-badge{display:inline-flex!important;padding:.28rem .52rem!important;border-radius:999px!important;background:#dcfce7!important;color:#166534!important;font-size:.68rem!important;font-weight:900!important;letter-spacing:.035em!important}
/* O menu SETTA reduz a área útil do Dashboard.
   Impede que filtros e botões transbordem sobre as colunas ao abrir a lateral. */
div[data-testid="stForm"]:has(.st-key-nf_dash_search) [data-testid="stHorizontalBlock"]{
  flex-wrap:wrap!important;
  min-width:0!important;
  gap:.7rem!important;
}
div[data-testid="stForm"]:has(.st-key-nf_dash_search) [data-testid="column"]{
  flex:1 1 215px!important;
  width:auto!important;
  min-width:min(100%,215px)!important;
  max-width:100%!important;
}
div[data-testid="stForm"]:has(.st-key-nf_dash_search) [data-testid="stSelectbox"],
div[data-testid="stForm"]:has(.st-key-nf_dash_search) [data-testid="stTextInput"]{
  min-width:0!important;
  max-width:100%!important;
  width:100%!important;
}
/* Evita saltos causados por transições do layout responsivo dos filtros. */
div[data-testid="stForm"]:has(.st-key-nf_dash_search) [data-testid="stHorizontalBlock"],
div[data-testid="stForm"]:has(.st-key-nf_dash_search) [data-testid="column"]{
  transition:none!important;
  animation:none!important;
}
.api-grid{display:grid!important;grid-template-columns:repeat(4,minmax(0,1fr))!important;gap:.7rem!important;margin:.25rem 0 .8rem!important}
.api-stat{background:#f8fafc!important;border:1px solid #e5e7eb!important;border-radius:10px!important;padding:.7rem .78rem!important}
.api-stat-label{font-size:.61rem!important;font-weight:900!important;letter-spacing:.055em!important;text-transform:uppercase!important;color:#64748b!important;margin-bottom:.28rem!important}
.api-stat-value{font-size:.92rem!important;font-weight:900!important;color:#111827!important;line-height:1.15!important;overflow-wrap:anywhere!important}
.setta-empty-state{border:1px dashed #cbd5e1!important;border-radius:12px!important;background:#f8fafc!important;padding:.85rem 1rem!important;color:#64748b!important;font-size:.76rem!important;font-weight:800!important;letter-spacing:.02em!important;text-transform:uppercase!important;margin:.1rem 0 .5rem!important}
.intro{background:#fff!important;border:1px solid #e5e8ee!important;border-radius:14px!important;padding:.9rem 1rem!important;color:#555c66!important;margin-bottom:1rem!important;box-shadow:0 3px 12px rgba(15,23,42,.035)!important}
.kpi-card.selected{outline:2px solid var(--accent)!important;outline-offset:1px!important}
/* Uma grade CSS substitui st.columns, evitando cards pulando de fila no
   rerun de abertura/fechamento da sidebar. Mantém dimensões mínimas nulas. */
.nf-kpi-grid{display:grid!important;grid-template-columns:repeat(4,minmax(0,1fr))!important;gap:.8rem!important;width:100%!important;min-width:0!important;margin:.5rem 0 .8rem!important}
.nf-kpi-grid.nf-kpi-sent{grid-template-columns:repeat(4,minmax(0,1fr))!important}
.nf-kpi-grid .kpi-card{min-width:0!important;width:100%!important;height:100%!important;box-sizing:border-box!important;overflow-wrap:anywhere!important;margin:0!important}
.nf-kpi-grid .kpi-label{white-space:normal!important;overflow-wrap:anywhere!important}
@media(max-width:980px){.nf-kpi-grid,.nf-kpi-grid.nf-kpi-sent{grid-template-columns:repeat(2,minmax(0,1fr))!important}}
@media(max-width:540px){.nf-kpi-grid{grid-template-columns:minmax(0,1fr)!important}.nf-kpi-grid.nf-kpi-sent{grid-template-columns:minmax(0,1fr)!important}}
.footer{text-align:center!important;color:#9298a1!important;font-size:.72rem!important;padding-top:1.2rem!important}
@media(max-width:900px){
  .section-title{font-size:1.14rem!important}
  .api-grid{grid-template-columns:repeat(2,minmax(0,1fr))!important}
}
</style>
""",
    unsafe_allow_html=True,
)

def recalc(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df

    def cell_text(value: object) -> str:
        try:
            if value is None or pd.isna(value):
                return ""
        except Exception:
            pass
        return str(value).strip()

    out = df.copy()
    names, stats, issues, normalized_dues = [], [], [], []

    for _, row in out.iterrows():
        due = parse_operational_due_date(row.get("vencimento"))
        normalized_dues.append(due)

        num = cell_text(row.get("numero_nf"))
        cnpj = digits_only(cell_text(row.get("cnpj_fornecedor")))
        supplier = cell_text(row.get("fornecedor_padrao"))
        nature = cell_text(row.get("natureza")).upper()
        company = cell_text(row.get("empresa_sigla")).upper()
        receiver = cell_text(
            row.get("pre_nota_recebedor")
            or row.get("recebedor")
        )

        missing = []
        if due is None:
            missing.append("vencimento")
        if not digits_only(num):
            missing.append("número NF")
        if not valid_cnpj(cnpj):
            missing.append("CNPJ")
        if not supplier:
            missing.append("fornecedor")
        if not nature:
            missing.append("natureza")
        if company not in {"SEN", "SEE", "STA"}:
            missing.append("empresa")
        if not receiver:
            missing.append("recebedor")

        names.append(build_final_name(due, num, supplier))

        current = cell_text(row.get("status")) or "REVISAR"
        xml_status = cell_text(row.get("xml_status_codigo"))
        origin = cell_text(row.get("origem_dados")).upper()

        # Campo obrigatório ausente sempre exige tratativa.
        # XML autorizado (cStat=100) pode ser aprovado automaticamente quando
        # todos os dados obrigatórios estiverem completos — inclusive natureza
        # recuperada da carga STSUP01. Casos PDF/baixa confiança continuam
        # respeitando a decisão manual do operador.
        if missing:
            final_status = "REVISAR"
        elif "XML" in origin and xml_status == "100":
            final_status = "APROVADO"
        else:
            final_status = (
                current
                if current in {"APROVADO", "REVISAR"}
                else "REVISAR"
            )

        stats.append(final_status)
        issues.append(
            "Campos pendentes: " + ", ".join(missing)
            if missing else ""
        )

    # Data usada no nome é a mesma registrada no manifesto e no banco.
    out["vencimento"] = normalized_dues
    out["nome_sugerido"] = names
    out["status"] = stats
    out["validacao"] = issues
    return out


def treatment_mask(df: pd.DataFrame) -> pd.Series:
    if df.empty:
        return pd.Series(False, index=df.index)
    return (
        df["nome_sugerido"].fillna("").astype(str).str.strip().eq("")
        | df["status"].fillna("").astype(str).ne("APROVADO")
        | df["validacao"].fillna("").astype(str).str.strip().ne("")
    )


def metrics(df: pd.DataFrame):
    pending = treatment_mask(df)
    ready = int((~pending).sum())
    values = [
        ("Documentos", len(df), "XML/PDF analisados"),
        ("Prontos", ready, "Sem tratativa"),
        ("Tratativas", int(pending.sum()), "Corrigir antes do ZIP"),
        ("Prioridade", int(df.get("prioridade_mrp", pd.Series(False, index=df.index)).fillna(False).astype(bool).sum()), "ZIP separado"),
    ]
    for col, (title, number, desc) in zip(st.columns(4), values):
        col.markdown(
            f'<div class="metric"><small>{title}</small><strong>{number}</strong><span>{desc}</span></div>',
            unsafe_allow_html=True,
        )


def excel_bytes(frame: pd.DataFrame, sheet: str = "Dados") -> bytes:
    """Gera XLSX seguro para dados vindos do Supabase.

    O Excel/openpyxl não aceita datetimes com timezone. A exportação usa uma
    cópia do DataFrame, converte timestamps com fuso para o horário local e
    remove somente a informação de timezone da célula. O DataFrame original
    e os registros persistidos permanecem inalterados.
    """
    export = frame.copy()

    def excel_safe_value(value):
        if value is None:
            return None

        try:
            if pd.isna(value):
                return None
        except Exception:
            pass

        if isinstance(value, pd.Timestamp):
            if value.tzinfo is not None:
                try:
                    value = value.tz_convert(TZ).tz_localize(None)
                except Exception:
                    value = value.tz_localize(None)
            return value.to_pydatetime()

        if isinstance(value, datetime):
            if value.tzinfo is not None:
                try:
                    value = value.astimezone(TZ).replace(tzinfo=None)
                except Exception:
                    value = value.replace(tzinfo=None)
            return value

        if isinstance(value, (dict, list, tuple, set)):
            return json.dumps(
                value,
                ensure_ascii=False,
                default=str,
            )

        item_method = getattr(value, "item", None)
        if callable(item_method):
            try:
                return excel_safe_value(item_method())
            except Exception:
                pass

        return value

    for column in export.columns:
        series = export[column]

        # DatetimeTZDtype precisa ser normalizado antes do to_excel.
        if isinstance(series.dtype, pd.DatetimeTZDtype):
            export[column] = (
                series.dt.tz_convert(TZ)
                .dt.tz_localize(None)
            )
            continue

        # Colunas object podem conter Timestamp/datetime individuais,
        # listas JSON ou escalares NumPy.
        if series.dtype == "object":
            export[column] = series.map(excel_safe_value)

    # Padrão operacional: a planilha exportada não leva None/NaN/células vazias.
    # Lacunas ficam explicitamente identificadas para não parecer falha de geração.
    for column in export.columns:
        series = export[column].astype(object)
        series = series.where(pd.notna(series), "NÃO INFORMADO")
        series = series.map(
            lambda value: (
                "NÃO INFORMADO"
                if isinstance(value, str) and not value.strip()
                else value
            )
        )
        export[column] = series

    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        export.to_excel(writer, index=False, sheet_name=sheet[:31])
    return buffer.getvalue()


def set_flash(key: str, level: str, message: str) -> None:
    st.session_state[key] = {"level": level, "message": message}


def show_flash(key: str) -> None:
    payload = st.session_state.pop(key, None)
    if not isinstance(payload, dict):
        return
    level = str(payload.get("level") or "info")
    message = str(payload.get("message") or "")
    fn = getattr(st, level, st.info)
    if message:
        fn(message)


def _format_update_timestamp(value: object) -> str:
    if value is None or str(value).strip() == "":
        return "Ainda não atualizada"
    try:
        ts = pd.to_datetime(value, errors="coerce", utc=True)
        if pd.isna(ts):
            return "Ainda não atualizada"
        return ts.tz_convert(TZ).strftime("%d/%m/%Y às %H:%M")
    except Exception:
        return str(value)


def _last_update_info(kind: str) -> tuple[str, str]:
    """Retorna data/hora real da última gravação e a origem, quando disponível."""
    if not db.configured():
        return "Banco não conectado", ""

    try:
        if kind == "pre":
            rows = db.list_pre_note_imports(limit=1)
            if not rows:
                return "Ainda não atualizada", ""
            row = rows[0]
            return (
                _format_update_timestamp(row.get("importado_em")),
                str(row.get("arquivo_nome") or "").strip(),
            )

        if kind == "mrp":
            row = _cached_db_mrp_load()
            if not row:
                return "Ainda não atualizada", ""
            files = row.get("arquivos") or []
            source = " + ".join(str(item) for item in files if str(item).strip())
            return _format_update_timestamp(row.get("atualizado_em")), source

        if kind == "suppliers":
            rows = db.list_supplier_imports(limit=1)
            if not rows:
                return "Ainda não atualizada", ""
            row = rows[0]
            return (
                _format_update_timestamp(row.get("importado_em")),
                str(row.get("arquivo_nome") or "").strip(),
            )

        if kind == "process":
            rows = db.list_process_records(limit=1)
            if not rows:
                return "Ainda não atualizada", ""
            row = rows[0]
            return (
                _format_update_timestamp(row.get("processado_em")),
                str(row.get("arquivo_final") or row.get("arquivo_original") or "").strip(),
            )
    except Exception:
        return "Não foi possível consultar", ""

    return "Ainda não atualizada", ""


def show_last_update(kind: str) -> None:
    updated, _source = _last_update_info(kind)
    st.caption(f"ATUALIZAÇÃO · {updated}")


@st.cache_data(show_spinner=False, max_entries=20)
def _read_uploaded_table_cached(
    raw: bytes,
    name: str,
    sheet_name: str | None,
    header_row: int | None,
) -> tuple[pd.DataFrame, list[str]]:
    suffix = Path(name.lower()).suffix.lower()

    if suffix == ".csv":
        for sep in [None, ";", ",", "\t"]:
            try:
                frame = pd.read_csv(
                    io.BytesIO(raw),
                    dtype=str,
                    sep=sep,
                    engine="python" if sep is None else "c",
                    header=header_row,
                ).fillna("")
                if frame.shape[1] > 1 or sep == "\t":
                    return frame, []
            except Exception:
                pass
        raise ValueError("Não foi possível interpretar o CSV.")

    if suffix in {".xls", ".xlt"}:
        try:
            book = pd.ExcelFile(io.BytesIO(raw), engine="xlrd")
            sheets = book.sheet_names
            selected = sheet_name if sheet_name in sheets else sheets[0]
            frame = pd.read_excel(
                io.BytesIO(raw),
                sheet_name=selected,
                dtype=str,
                header=header_row,
                engine="xlrd",
            ).fillna("")
            return frame, sheets
        except Exception as exc:
            raise ValueError(f"Não foi possível abrir o arquivo {suffix}: {exc}") from exc

    # XLSX / XLTX: leitura streaming. Evita o travamento causado por relatórios
    # do Protheus com grande área formatada/used-range.
    try:
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        sheets = list(wb.sheetnames)
        selected = sheet_name if sheet_name in sheets else sheets[0]
        ws = wb[selected]

        rows = []
        started = False
        blank_streak = 0
        max_rows = 250_000

        for row in ws.iter_rows(values_only=True):
            values = list(row)
            is_blank = not any(v is not None and str(v).strip() != "" for v in values)

            if is_blank:
                if started:
                    blank_streak += 1
                    if blank_streak >= 150:
                        break
                continue

            started = True
            blank_streak = 0
            rows.append(values)
            if len(rows) >= max_rows:
                raise ValueError(
                    "A planilha excede 250.000 linhas úteis. Gere o relatório novamente com apenas os dados necessários."
                )

        wb.close()

        if not rows:
            return pd.DataFrame(), sheets

        width = max(len(row) for row in rows)
        rows = [row + [None] * (width - len(row)) for row in rows]

        if header_row is None:
            frame = pd.DataFrame(rows)
        else:
            h = int(header_row)
            if h >= len(rows):
                return pd.DataFrame(), sheets
            columns = [
                str(v).strip() if v is not None and str(v).strip() else f"COL_{i+1}"
                for i, v in enumerate(rows[h])
            ]
            frame = pd.DataFrame(rows[h + 1 :], columns=columns)

        return frame.fillna(""), sheets
    except Exception as exc:
        raise ValueError(f"Não foi possível abrir o arquivo {suffix or 'Excel'}: {exc}") from exc


def read_uploaded_table(
    uploaded,
    sheet_name: str | None = None,
    header_row: int | None = 0,
) -> tuple[pd.DataFrame, list[str]]:
    return _read_uploaded_table_cached(
        uploaded.getvalue(),
        uploaded.name,
        sheet_name,
        header_row,
    )


def guess_column(columns, tokens: list[str]) -> str | None:
    normalized = {c: re.sub(r"\W", "", str(c).upper()) for c in columns}
    for token in tokens:
        nt = re.sub(r"\W", "", token.upper())
        for col, value in normalized.items():
            if nt == value:
                return col
    for token in tokens:
        nt = re.sub(r"\W", "", token.upper())
        for col, value in normalized.items():
            if nt in value:
                return col
    return None


def normalized_nf(value) -> str:
    digits = digits_only(value)
    return digits.lstrip("0") or ("0" if digits else "")


def normalized_material_code(value) -> str:
    raw = str(value or "").strip()
    digits = digits_only(raw)
    if digits and re.fullmatch(r"[\d\s.\-/]+", raw):
        return digits.lstrip("0") or "0"
    return normalize_text(raw)


def pre_note_key(numero_nf, cnpj) -> str:
    nf = normalized_nf(numero_nf)
    doc = digits_only(cnpj)
    return f"{nf}|{doc}" if nf and doc else ""


def normalized_business_date(value) -> date | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    parsed = pd.to_datetime(value, errors="coerce", dayfirst=True)
    return None if pd.isna(parsed) else parsed.date()


def date_nf_key(data_pre_nota, numero_nf) -> str:
    op_date = normalized_business_date(data_pre_nota)
    nf = normalized_nf(numero_nf)
    return f"{op_date.isoformat()}|{nf}" if op_date and nf else ""


def supplier_name_from_cnpj(cnpj: object) -> str:
    doc = digits_only(cnpj)
    if not doc:
        return ""
    suppliers = supplier_dataframe(st.session_state.suppliers)
    if suppliers.empty:
        return ""
    hit = suppliers[
        suppliers["cnpj"].map(digits_only).eq(doc)
        & suppliers["ativo"].fillna(True).astype(bool)
    ]
    if hit.empty:
        return ""
    return str(hit.iloc[0].get("nome_padrao") or "").strip()


def supplier_validation_name(value: object) -> str:
    raw = str(value or "").strip()
    if not raw or raw.upper() == "NÃO LOCALIZADO":
        return ""
    # A validação do vínculo usa o nome efetivamente presente nos relatórios.
    # A base de fornecedores pode complementar o nome da pré-nota quando necessário,
    # mas não deve substituir os dois lados por uma inferência fuzzy antes da comparação.
    return normalize_text(raw)


def supplier_similarity(name_a: object, name_b: object) -> int:
    a = supplier_validation_name(name_a)
    b = supplier_validation_name(name_b)
    if not a or not b:
        return 0
    if a == b:
        return 100

    # Combina comparação por conjunto e por ordem de palavras para evitar
    # falsos positivos como um nome muito curto contido em outro fornecedor.
    set_score = float(fuzz.token_set_ratio(a, b))
    sort_score = float(fuzz.token_sort_ratio(a, b))
    score = int(round((set_score * 0.55) + (sort_score * 0.45)))

    a_tokens = set(a.split())
    b_tokens = set(b.split())
    common = a_tokens & b_tokens
    min_tokens = min(len(a_tokens), len(b_tokens))
    max_tokens = max(len(a_tokens), len(b_tokens))

    # Quando os nomes compartilham pelo menos duas palavras relevantes e
    # possuem boa cobertura mútua, reforça a equivalência sem aceitar siglas
    # isoladas como correspondência automática.
    if (
        len(common) >= 2
        and min_tokens >= 2
        and max_tokens > 0
        and len(common) / max_tokens >= 0.60
    ):
        score = max(score, 90)

    return min(100, max(0, score))



def reconcile_launch_report(launch_report: pd.DataFrame) -> dict:
    """Confere somente NFs enviadas: identidade do fornecedor + TES AE completo.

    Só é executado após leitura de um STSUP01 válido. Não confirma por
    similaridade e revalida também as confirmações antigas.
    """
    if not isinstance(launch_report, pd.DataFrame) or launch_report.empty:
        # Não alterar confirmações existentes por falha ou base vazia.
        return {"lancados": 0, "verificados": 0, "revisao": 0}

    required = {"numero_nf", "fornecedor_codigo", "fornecedor", "tes"}
    if not required.issubset(launch_report.columns):
        raise ValueError("STSUP01 sem colunas necessárias para validação de TES (AE).")

    if SAVE_NF_HISTORY and db.configured():
        records = pd.DataFrame(_cached_db_process_records())
    else:
        records = pd.DataFrame(st.session_state.get("current_test_manifest") or [])

    if records.empty or "enviado_em" not in records.columns:
        return {"lancados": 0, "verificados": 0, "revisao": 0}

    types = records.get(
        "tipo_documento", pd.Series("NF-e", index=records.index)
    ).fillna("NF-e")
    sent = records[
        ~types.map(is_cte_document_type)
        & pd.to_datetime(records["enviado_em"], errors="coerce", utc=True).notna()
    ].copy()
    if sent.empty:
        return {"lancados": 0, "verificados": 0, "revisao": 0}

    report = launch_report.copy()
    report["numero_nf"] = report["numero_nf"].map(normalized_nf)
    # O cadastro SETTA só associa CNPJ a código+fornecedor quando consegue
    # desambiguar filiais/lojas; quando não consegue, aplica nome exato.
    report["cnpj_resolvido"], _ = _supplier_cnpj_lookup(report)
    report_by_nf = {
        nf: group.to_dict(orient="records")
        for nf, group in report.groupby("numero_nf", sort=False)
        if nf
    }
    checked_ids, launched_ids, review_ids = [], [], []
    for _, row in sent.iterrows():
        record_id = str(row.get("id") or row.get("file_id") or "").strip()
        if not record_id:
            continue
        checked_ids.append(record_id)
        nf = normalized_nf(row.get("numero_nf"))
        if not nf:
            continue
        outcome = validar_lancamento_nf(
            row.to_dict(),
            report_by_nf.get(nf, []),
            normalizar_nome=supplier_validation_name,
            similaridade=supplier_similarity,
            normalizar_codigo=_supplier_code_norm,
            somente_digitos=digits_only,
        )
        if outcome == "CONFIRMADO":
            launched_ids.append(record_id)
        elif outcome == "CONFERIR_FORNECEDOR":
            review_ids.append(record_id)

    if SAVE_NF_HISTORY and db.configured():
        result = db.reconcile_launches(launched_ids, checked_ids, review_ids)
        try:
            _cached_db_process_records.clear()
        except Exception:
            pass
        return result

    now_iso = now_local().isoformat(timespec="seconds")
    launched_set, checked_set, review_set = (
        set(launched_ids), set(checked_ids), set(review_ids)
    )
    manifest = list(st.session_state.get("current_test_manifest") or [])
    for row in manifest:
        row_id = str(row.get("id") or row.get("file_id") or "").strip()
        if row_id not in checked_set:
            continue
        row["lancamento_verificado_em"] = now_iso
        row["lancamento_conferencia_pendente"] = row_id in review_set
        if row_id in launched_set:
            row["lancado_em"] = row.get("lancado_em") or now_iso
        else:
            # Corrigir inclusive confirmação antiga feita com TES vazio.
            row["lancado_em"] = None
    st.session_state.current_test_manifest = manifest
    return {
        "lancados": len(launched_set),
        "verificados": len(checked_set),
        "revisao": len(review_set),
    }


def mrp_row_key(row: pd.Series | dict) -> str:
    nf = normalized_nf(row.get("numero_nf"))
    supplier = str(
        row.get("fornecedor_validacao")
        or row.get("fornecedor")
        or ""
    ).strip()
    supplier_norm = supplier_validation_name(supplier)

    if nf and supplier_norm:
        return f"{nf}|{supplier_norm}"
    return nf




def pre_supplier_name(row: pd.Series | dict) -> str:
    direct = str(row.get("fornecedor") or "").strip()
    if direct and direct.upper() != "NÃO LOCALIZADO":
        return direct
    return supplier_name_from_cnpj(row.get("cnpj"))


def match_pre_note_to_mrp(
    pre_row: pd.Series | dict,
    summary: pd.DataFrame,
    min_supplier_score: int = 0,
) -> dict:
    """Vincula Pré-nota ao MRP por NF e usa fornecedor apenas para desambiguação."""
    result = {
        "matched": False,
        "situacao": "NÃO LOCALIZADA NO IMPACTO MRP",
        "score_fornecedor": 0,
        "row": None,
    }
    if not isinstance(summary, pd.DataFrame) or summary.empty:
        result["situacao"] = "IMPACTO MRP NÃO CARREGADO"
        return result

    nf = normalized_nf(pre_row.get("numero_nf"))
    if not nf:
        result["situacao"] = "NF INVÁLIDA"
        return result

    if "numero_nf" not in summary.columns:
        return result

    candidates = summary[
        summary["numero_nf"].map(normalized_nf).eq(nf)
    ].copy()
    if candidates.empty:
        return result

    pre_supplier = pre_supplier_name(pre_row)
    pre_supplier_norm = supplier_validation_name(pre_supplier)

    candidates["_supplier_norm"] = candidates.get(
        "fornecedor",
        pd.Series("", index=candidates.index),
    ).map(supplier_validation_name)

    if pre_supplier_norm:
        candidates["_supplier_exact"] = candidates["_supplier_norm"].eq(
            pre_supplier_norm
        )
        candidates["_score_supplier"] = candidates.get(
            "fornecedor",
            pd.Series("", index=candidates.index),
        ).map(lambda value: supplier_similarity(pre_supplier, value))
    else:
        candidates["_supplier_exact"] = False
        candidates["_score_supplier"] = 0

    sort_cols = ["_supplier_exact", "_score_supplier"]
    ascending = [False, False]
    if "prioridade" in candidates.columns:
        sort_cols.append("prioridade")
        ascending.append(True)
    if "data_cm" in candidates.columns:
        sort_cols.append("data_cm")
        ascending.append(True)

    candidates = candidates.sort_values(
        sort_cols,
        ascending=ascending,
        na_position="last",
    )

    best = candidates.iloc[0]
    best_score = int(best.get("_score_supplier") or 0)
    exact = bool(best.get("_supplier_exact"))

    if len(candidates) == 1:
        situacao = (
            "OK - FORNECEDOR IDÊNTICO"
            if exact
            else "OK - NF ÚNICA"
        )
    else:
        situacao = (
            "OK - FORNECEDOR IDÊNTICO"
            if exact
            else "OK - FORNECEDOR MAIS SEMELHANTE"
        )

    result.update(
        matched=True,
        situacao=situacao,
        score_fornecedor=100 if exact else best_score,
        row=best.to_dict(),
    )
    return result


def match_mrp_to_pre_note(
    mrp_row: pd.Series | dict,
    pre_notes: pd.DataFrame,
    min_supplier_score: int = 0,
) -> dict:
    """Vincula MRP à Pré-nota por NF e usa fornecedor apenas para desambiguação."""
    result = {
        "matched": False,
        "situacao": "AUSENTE NAS PRÉ-NOTAS",
        "score_fornecedor": None,
        "row": None,
    }
    if not isinstance(pre_notes, pd.DataFrame) or pre_notes.empty:
        return result

    nf = normalized_nf(mrp_row.get("numero_nf"))
    if not nf:
        result["situacao"] = "NF INVÁLIDA"
        return result

    candidates = pre_notes[
        pre_notes["numero_nf"].map(normalized_nf).eq(nf)
    ].copy()
    if candidates.empty:
        return result

    mrp_supplier = str(
        mrp_row.get("fornecedor")
        or mrp_row.get("fornecedor_validacao")
        or ""
    ).strip()
    mrp_supplier_norm = supplier_validation_name(mrp_supplier)

    candidates["_supplier_pre"] = candidates.apply(
        pre_supplier_name,
        axis=1,
    )
    candidates["_supplier_norm"] = candidates["_supplier_pre"].map(
        supplier_validation_name
    )

    if mrp_supplier_norm:
        candidates["_supplier_exact"] = candidates["_supplier_norm"].eq(
            mrp_supplier_norm
        )
        candidates["_score_supplier"] = candidates["_supplier_pre"].map(
            lambda value: supplier_similarity(value, mrp_supplier)
        )
    else:
        candidates["_supplier_exact"] = False
        candidates["_score_supplier"] = 0

    candidates = candidates.sort_values(
        ["_supplier_exact", "_score_supplier"],
        ascending=[False, False],
        na_position="last",
    )

    best = candidates.iloc[0]
    best_score = int(best.get("_score_supplier") or 0)
    exact = bool(best.get("_supplier_exact"))

    if len(candidates) == 1:
        situacao = (
            "OK - FORNECEDOR IDÊNTICO"
            if exact
            else "OK - NF ÚNICA"
        )
    else:
        situacao = (
            "OK - FORNECEDOR IDÊNTICO"
            if exact
            else "OK - FORNECEDOR MAIS SEMELHANTE"
        )

    result.update(
        matched=True,
        situacao=situacao,
        score_fornecedor=100 if exact else best_score,
        row=best.to_dict(),
    )
    return result


def priority_key(numero_nf, fornecedor) -> str:
    nf = normalized_nf(numero_nf)
    nome = normalize_text(fornecedor)
    return f"{nf}|{nome}" if nf and nome else ""


def standard_supplier_name(name: object) -> str:
    raw = str(name or "").strip()
    if not raw:
        return ""
    matched = match_supplier("", raw, st.session_state.suppliers)
    return str(matched.get("nome_padrao") or raw).strip()



def _supplier_code_norm(value: object) -> str:
    digits = digits_only(value)
    return (digits.lstrip("0") or "0") if digits else ""


def _join_unique(values) -> str:
    out = []
    seen = set()
    for value in values:
        text_value = str(value or "").strip()
        if not text_value or text_value.lower() == "nan" or text_value in seen:
            continue
        seen.add(text_value)
        out.append(text_value)
    return ", ".join(out)


@st.cache_data(show_spinner=False, max_entries=8)
def _clean_mrp_materials_cached(raw: bytes, name: str) -> tuple[pd.DataFrame, dict]:
    suffix = Path(name.lower()).suffix.lower()
    rows = []

    if suffix in {".xlsx", ".xltx"}:
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        try:
            ws = wb[wb.sheetnames[0]]
            for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if idx == 1:
                    continue
                projeto = row[1] if len(row) > 1 else None
                produto = row[2] if len(row) > 2 else None
                data_cm = row[5] if len(row) > 5 else None
                rows.append((projeto, produto, data_cm))
        finally:
            wb.close()
        base = pd.DataFrame(rows, columns=["projeto", "produto", "data_cm"])
    else:
        temp, _ = _read_uploaded_table_cached(raw, name, None, None)
        if temp.shape[1] < 6:
            raise ValueError("O relatório de Materiais precisa conter pelo menos as colunas A até F.")
        base = pd.DataFrame({
            "projeto": temp.iloc[:, 1],
            "produto": temp.iloc[:, 2],
            "data_cm": temp.iloc[:, 5],
        })

    base["produto"] = base["produto"].map(normalized_material_code)
    base["projeto"] = (
        base["projeto"].fillna("").astype(str).str.replace(r"\.0$", "", regex=True).str.strip()
    )
    base["data_cm"] = pd.to_datetime(base["data_cm"], errors="coerce", dayfirst=True).dt.date

    total_raw = len(base)
    invalid = int((base["produto"].eq("") | base["data_cm"].isna()).sum())
    base = base[base["produto"].ne("") & base["data_cm"].notna()].copy()

    cleaned = (
        base.groupby(["produto", "data_cm"], as_index=False, dropna=False)
        .agg(
            ops=("projeto", _join_unique),
            linhas_origem=("projeto", "size"),
        )
        .sort_values(["produto", "data_cm"], ascending=[True, True])
        .reset_index(drop=True)
    )

    stats = {
        "linhas_origem": total_raw,
        "invalidas": invalid,
        "linhas_limpas": len(cleaned),
        "produtos": int(cleaned["produto"].nunique()) if not cleaned.empty else 0,
        "linhas_unificadas": max(0, total_raw - invalid - len(cleaned)),
    }
    return cleaned, stats


def _clean_mrp_materials_api_snapshot(
    payload: dict,
) -> tuple[pd.DataFrame, dict]:
    """Converte a carga automática do Gestão de Entregas para a base do MRP."""
    payload = payload if isinstance(payload, dict) else {}
    rows = payload.get("itens") or []
    carga = payload.get("carga") or {}

    base = pd.DataFrame(rows)
    if base.empty:
        base = pd.DataFrame(columns=["projeto", "produto", "data_cm"])

    for col in ("projeto", "produto", "data_cm"):
        if col not in base.columns:
            base[col] = None

    base["produto"] = base["produto"].map(normalized_material_code)
    base["projeto"] = (
        base["projeto"]
        .fillna("")
        .astype(str)
        .str.replace(r"\.0$", "", regex=True)
        .str.strip()
    )
    # A API usa ISO (YYYY-MM-DD); dayfirst inverteria dias e meses e
    # poderia transformar outras linhas da mesma carga em NaT.
    base["data_cm"] = pd.to_datetime(
        base["data_cm"], errors="coerce", format="%Y-%m-%d",
    ).dt.date

    total_raw = len(base)
    invalid = int(
        (
            base["produto"].eq("")
            | base["projeto"].eq("")
            | base["data_cm"].isna()
        ).sum()
    )
    base = base[
        base["produto"].ne("")
        & base["projeto"].ne("")
        & base["data_cm"].notna()
    ].copy()

    cleaned = (
        base.groupby(
            ["produto", "data_cm"],
            as_index=False,
            dropna=False,
        )
        .agg(
            ops=("projeto", _join_unique),
            linhas_origem=("projeto", "size"),
        )
        .sort_values(
            ["produto", "data_cm"],
            ascending=[True, True],
        )
        .reset_index(drop=True)
    )

    stats = {
        "linhas_origem": total_raw,
        "invalidas": invalid,
        "linhas_limpas": len(cleaned),
        "produtos": (
            int(cleaned["produto"].nunique())
            if not cleaned.empty
            else 0
        ),
        "linhas_unificadas": max(
            0,
            total_raw - invalid - len(cleaned),
        ),
        "fonte_materiais": "API Gestão de Entregas",
        "filtro_materiais": str(
            carga.get("filtro") or "PENDÊNCIA SEM ESTOQUE"
        ),
        "carga_materiais_id": carga.get("carga_id"),
        "carga_materiais_em": (
            carga.get("ativada_em")
            or carga.get("criada_em")
            or carga.get("ultima_verificacao_em")
        ),
    }
    return cleaned, stats


@st.cache_data(ttl=5, show_spinner=False, max_entries=4)
def _load_materials_api_current_cached() -> dict:
    if not db.configured():
        return {}
    try:
        payload = db.load_materials_api_current()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _materials_load_id(value) -> int:
    text = str(value or "").strip()
    return int(text) if text.isascii() and text.isdecimal() and len(text) <= 20 else 0


def refresh_mrp_from_materials_api() -> dict:
    """Aplica uma nova carga de Materiais ao STSUP01 já confirmado."""
    status = _cached_materials_api_status() or {}
    carga_id = _materials_load_id(status.get("carga_id"))
    if not status.get("disponivel") or not carga_id:
        return {"ok": False, "motivo": "API_SEM_CARGA"}

    current_stats = st.session_state.get("mrp_priority_stats") or {}
    applied = _materials_load_id(current_stats.get("carga_materiais_id"))
    if applied == carga_id:
        return {"ok": True, "recalculado": False, "carga_id": carga_id}
    if applied > carga_id:
        return {"ok": False, "motivo": "CARGA_ANTERIOR", "carga_id": carga_id}

    current_detail = st.session_state.get("mrp_impact_detail")
    entry_cols = [
        "data_pre_nota", "numero_nf", "fornecedor_codigo", "fornecedor",
        "cr", "desc_cr", "natureza", "produto", "descricao", "tes",
    ]
    if (
        not isinstance(current_detail, pd.DataFrame) or current_detail.empty
        or not {"data_pre_nota", "numero_nf", "produto"}.issubset(current_detail.columns)
    ):
        return {"ok": False, "motivo": "SEM_BASE_STSUP01", "carga_id": carga_id}

    payload = _load_materials_api_current_cached() or {}
    metadata = payload.get("carga")
    rows = payload.get("itens")
    if not payload.get("disponivel") or not isinstance(metadata, dict):
        return {"ok": False, "motivo": "API_SEM_CARGA", "carga_id": carga_id}
    if _materials_load_id(metadata.get("carga_id")) != carga_id:
        return {"ok": False, "motivo": "VERSAO_MUDOU", "carga_id": carga_id}
    if not isinstance(rows, list) or metadata.get("total_itens") != len(rows):
        return {"ok": False, "motivo": "CARGA_INCOMPLETA", "carga_id": carga_id}

    entries = current_detail.reindex(columns=entry_cols, fill_value="").copy()
    materials, mat_stats = _clean_mrp_materials_api_snapshot(payload)
    if mat_stats.get("invalidas"):
        return {"ok": False, "motivo": "CARGA_INCOMPLETA", "carga_id": carga_id}
    detail, summary, impact_stats = _build_mrp_impact(materials, entries)
    detail = _filter_excluded_nfs(detail)
    summary = _filter_excluded_nfs(summary)

    old_files = tuple(st.session_state.get("mrp_priority_files") or ())
    nf_source = old_files[1] if len(old_files) > 1 else "Último STSUP01 persistido"
    files = (f"API Gestão de Entregas · carga {carga_id}", nf_source)
    stats = {**current_stats, **mat_stats, **impact_stats}
    high = summary[summary["prioridade"].eq("ALTA")] if not summary.empty else pd.DataFrame()

    # Não declarar a carga nova no app se a gravação falhar.
    persisted = db.save_mrp_load(
        dataframe_records_for_db(detail), dataframe_records_for_db(summary), list(files), stats,
    )
    if not persisted.get("ok"):
        return {"ok": False, "motivo": "GRAVACAO_NAO_CONFIRMADA", "carga_id": carga_id}

    _invalidate_mrp_cache()
    st.session_state.mrp_impact_detail = detail
    st.session_state.mrp_priority_summary = summary
    st.session_state.mrp_priority_stats = stats
    st.session_state.mrp_priority_files = files
    st.session_state.priority_date_nf_keys = set(
        high.get("data_nf", pd.Series(dtype=str)).dropna().astype(str).tolist()
    )
    st.session_state.priority_nf_numbers = set(
        high.get("numero_nf", pd.Series(dtype=str)).dropna().astype(str).tolist()
    )
    st.session_state.priority_nf_doc_keys = set()
    st.session_state.priority_nf_keys = set()
    return {"ok": True, "recalculado": True, "carga_id": carga_id}


def _sync_materials_mrp() -> dict:
    """Mantém o cálculo anterior e informa uma falha sem republicar NFs."""
    if not SAVE_NF_HISTORY or not db.configured():
        return {"checked": False}
    try:
        result = refresh_mrp_from_materials_api()
    except Exception as exc:
        print(f"NF_MATERIAIS_SYNC erro={type(exc).__name__}", flush=True)
        result = {"ok": False, "motivo": "ERRO"}
    if result.get("ok"):
        st.session_state.pop("_central_materials_warning", None)
        if result.get("recalculado"):
            _refresh_missing_mrp_analysis()
            st.session_state.base_analysis_ready = True
            st.session_state.base_analysis_at = now_local().isoformat(timespec="seconds")
    else:
        reason = {
            "API_SEM_CARGA": "Nenhuma carga disponível na origem.",
            "SEM_BASE_STSUP01": "Aguardando uma base NF/STSUP01 válida.",
            "VERSAO_MUDOU": "A origem mudou durante a leitura. Recarregue para conferir.",
            "CARGA_ANTERIOR": "A API retornou uma versão anterior à análise.",
            "CARGA_INCOMPLETA": "A API retornou uma carga incompleta ou inválida.",
            "GRAVACAO_NAO_CONFIRMADA": "A Central não confirmou a gravação.",
        }.get(result.get("motivo"), "Não foi possível atualizar a análise.")
        st.session_state["_central_materials_warning"] = f"Materiais: {reason} Análise anterior preservada."
    return result


def _stsup01_operational_date(value):
    """Datas STSUP01: suporta célula Excel, texto e número serial da Central.

    O normalizador SheetJS usa cellDates=False, entregando datas Excel como
    dias desde 1899-12-30. Não tratar esses valores como Unix timestamps.
    """
    if value is None or isinstance(value, bool):
        return pd.NaT
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return pd.NaT
        if 20000 <= number <= 90000:
            return pd.to_datetime(number, unit="D", origin="1899-12-30", errors="coerce")
        return pd.NaT
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return pd.NaT
        if re.fullmatch(r"\d{4,5}(?:[.,]\d+)?", text):
            try:
                number = float(text.replace(",", "."))
            except ValueError:
                return pd.NaT
            if 20000 <= number <= 90000:
                return pd.to_datetime(number, unit="D", origin="1899-12-30", errors="coerce")
            return pd.NaT
        value = text
    return pd.to_datetime(value, errors="coerce", dayfirst=True)


def _stsup01_tes_cell(row) -> str:
    """Coluna AE do STSUP01; coluna omitida/vazia significa TES não informado."""
    if len(row) <= 30:
        return ""
    value = row[30]
    try:
        if pd.isna(value):
            return ""
    except (ValueError, TypeError):
        pass
    text = str(value).strip()
    return "" if text.lower() in {"none", "nan", "nat", "null", "<na>"} else text


@st.cache_data(show_spinner=False, max_entries=8)
def _clean_mrp_nf_cached(
    raw: bytes,
    name: str,
    reference_date_iso: str,
) -> tuple[pd.DataFrame, dict]:
    reference_date = date.fromisoformat(reference_date_iso)
    cutoff = reference_date - timedelta(days=29)
    suffix = Path(name.lower()).suffix.lower()

    columns = [
        "data_pre_nota", "numero_nf", "fornecedor_codigo", "fornecedor",
        "cr", "desc_cr", "natureza", "produto", "descricao", "tes",
    ]
    rows = []
    total_raw = 0
    dropped_tes = 0
    dropped_date = 0
    invalid_date = 0

    def accept(values):
        nonlocal total_raw, dropped_tes, dropped_date, invalid_date
        total_raw += 1

        tes = str(values[9] or "").strip()
        if re.fullmatch(r"\d{3}(?:\.0+)?", tes):
            dropped_tes += 1
            return

        parsed = _stsup01_operational_date(values[0])
        if pd.isna(parsed):
            invalid_date += 1
            return

        op_date = parsed.date()
        if op_date < cutoff or op_date > reference_date:
            dropped_date += 1
            return

        numero_nf = normalized_nf(values[1])
        produto = normalized_material_code(values[7])
        fornecedor_codigo = _supplier_code_norm(values[2])
        fornecedor = str(values[3] or "").strip()

        if not numero_nf or not produto or not fornecedor_codigo:
            return

        rows.append({
            "data_pre_nota": op_date,
            "numero_nf": numero_nf,
            "fornecedor_codigo": fornecedor_codigo,
            "fornecedor": fornecedor,
            "cr": re.sub(r"\.0$", "", str(values[4] or "").strip()),
            "desc_cr": str(values[5] or "").strip(),
            "natureza": str(values[6] or "").strip(),
            "produto": produto,
            "descricao": str(values[8] or "").strip(),
            "tes": tes,
        })

    if suffix in {".xlsx", ".xltx"}:
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        try:
            ws = wb[wb.sheetnames[0]]
            if "SALDOS EM ESTOQUE" in normalize_text(ws.title):
                raise ValueError(
                    "ARQUIVO INCORRETO NA FONTE NF: a planilha recebida contém "
                    f"a aba '{ws.title}' ({ws.max_column} colunas), "
                    "não o relatório de NFs STSUP01. "
                    "Corrija o arquivo de origem na Central SETTA; "
                    "o MRP anterior foi preservado."
                )
            for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if idx <= 2:
                    continue
                if len(row) < 13:
                    continue
                accept((
                    row[0], row[3], row[4], row[5], row[6],
                    row[7], row[8], row[11], row[12], _stsup01_tes_cell(row),
                ))
        finally:
            wb.close()
    else:
        temp, _ = _read_uploaded_table_cached(raw, name, None, None)
        if temp.shape[1] < 13:
            raise ValueError("STSUP01 sem colunas mínimas de A até M.")
        for row in temp.itertuples(index=False, name=None):
            accept((
                row[0], row[3], row[4], row[5], row[6],
                row[7], row[8], row[11], row[12], _stsup01_tes_cell(row),
            ))

    # Evita persistir uma fotografia MRP vazia após falha de interpretação.
    if total_raw and invalid_date and not rows and dropped_date == 0:
        raise ValueError(
            "STSUP01 com datas inválidas: o cálculo anterior foi preservado. "
            "Confirme o formato da coluna A."
        )
    base = pd.DataFrame(rows, columns=columns)
    stats = {
        "linhas_origem": total_raw,
        "linhas_30_dias_tes": len(base),
        "descartadas_tes": dropped_tes,
        "descartadas_data": dropped_date,
        "datas_invalidas": invalid_date,
        "inicio_periodo": cutoff,
        "fim_periodo": reference_date,
    }
    return base, stats


@st.cache_data(show_spinner=False, max_entries=8)
def _extract_launch_report_cached(
    raw: bytes,
    name: str,
) -> pd.DataFrame:
    """Extrai STSUP01 completo, inclusive TES (AE), sem filtro de 30 dias/TES."""
    suffix = Path(name.lower()).suffix.lower()
    rows = []
    digitacao = []

    def append_row(values):
        nf = normalized_nf(values[0])
        if nf:
            parsed = _stsup01_operational_date(values[4])
            if pd.notna(parsed):
                digitacao.append(parsed.date())
            rows.append({
                "numero_nf": nf,
                "fornecedor_codigo": _supplier_code_norm(values[1]),
                "fornecedor": str(values[2] or "").strip(),
                "tes": values[3],
            })

    if suffix in {".xlsx", ".xltx"}:
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        try:
            ws = wb[wb.sheetnames[0]]
            if ws.max_column < 13:
                raise ValueError("STSUP01 sem colunas mínimas de A até M.")
            for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if idx <= 2:
                    continue
                append_row((row[3], row[4], row[5], _stsup01_tes_cell(row), row[0]))
        finally:
            wb.close()
    else:
        temp, _ = _read_uploaded_table_cached(raw, name, None, None)
        if temp.shape[1] < 13:
            raise ValueError("STSUP01 sem colunas mínimas de A até M.")
        for row in temp.itertuples(index=False, name=None):
            append_row((row[3], row[4], row[5], _stsup01_tes_cell(row), row[0]))

    if not rows:
        return pd.DataFrame(
            columns=["numero_nf", "fornecedor_codigo", "fornecedor", "tes"]
        )
    frame = pd.DataFrame(rows)
    frame["_supplier_norm"] = frame["fornecedor"].map(supplier_validation_name)
    result = (
        frame.drop_duplicates(
            ["numero_nf", "fornecedor_codigo", "_supplier_norm", "tes"],
            keep="last",
        )
        .drop(columns="_supplier_norm")
        .reset_index(drop=True)
    )
    result.attrs['sts_digitacao_max'] = max(digitacao).isoformat() if digitacao else None
    result.attrs['sts_digitacao_min'] = min(digitacao).isoformat() if digitacao else None
    return result


@st.cache_data(show_spinner=False, max_entries=3)
def _supplier_code_index_cached(raw_suppliers: pd.DataFrame) -> dict:
    """Indexa o cadastro ativo uma única vez por versão do DataFrame.

    Sem estado mutável global: novas cargas de fornecedores invalidam
    naturalmente o cache pela mudança dos dados de entrada.
    """
    suppliers = supplier_dataframe(raw_suppliers)
    if suppliers.empty:
        return {}
    suppliers = suppliers[suppliers["ativo"]].copy()
    suppliers["_codigo_norm"] = suppliers["codigo"].map(_supplier_code_norm)
    suppliers = suppliers[
        suppliers["_codigo_norm"].ne("")
        & suppliers["cnpj"].map(valid_cnpj)
    ]
    by_code = {}
    for code, group in suppliers.groupby("_codigo_norm", sort=False):
        options = []
        for _, row in group.iterrows():
            variants = (
                str(row.get("nome_padrao") or ""),
                str(row.get("nome_fantasia") or ""),
                *str(row.get("aliases") or "").split("|"),
            )
            options.append((digits_only(row.get("cnpj")), variants))
        by_code[code] = tuple(options)
    return by_code


def _supplier_cnpj_lookup(entries: pd.DataFrame) -> tuple[pd.Series, int]:
    if entries.empty:
        return pd.Series(dtype=str, index=entries.index), 0
    by_code = _supplier_code_index_cached(st.session_state.suppliers)
    if not by_code:
        return pd.Series([""] * len(entries), index=entries.index), len(entries)

    cache = {}
    unresolved = 0
    result = []
    for _, row in entries.iterrows():
        code = _supplier_code_norm(row.get("fornecedor_codigo"))
        desc = str(row.get("fornecedor") or "").strip()
        cache_key = (code, normalize_text(desc))
        if cache_key in cache:
            cnpj = cache[cache_key]
            result.append(cnpj)
            if not cnpj:
                unresolved += 1
            continue

        group = by_code.get(code) or ()
        cnpj = ""
        docs = {doc for doc, _ in group if doc}
        if len(docs) == 1 and desc:
            # Mesmo código não prova a identidade do fornecedor: códigos
            # importados podem divergir entre filiais e bases do TOTVS.
            supplier_doc, variants = group[0]
            name_score = max(
                (supplier_similarity(desc, variant) for variant in variants),
                default=0,
            )
            if name_score >= 80:
                cnpj = supplier_doc
        elif len(docs) > 1 and desc:
            # Um código pode possuir vários CNPJs/lojas. Desambiguar
            # somente com nome fortemente aderente e vencedor isolado.
            ranked = []
            for supplier_doc, variants in group:
                score = max(
                    (supplier_similarity(desc, variant) for variant in variants),
                    default=0,
                )
                ranked.append((score, supplier_doc))
            ranked.sort(reverse=True)
            if ranked and ranked[0][0] >= 90:
                best_score, best_doc = ranked[0]
                runner_up = max(
                    (score for score, doc in ranked[1:] if doc != best_doc),
                    default=0,
                )
                # Duas filiais com nomes quase iguais não podem ser
                # diferenciadas com segurança só pela razão social.
                if best_score - runner_up >= 10 and runner_up < 82:
                    cnpj = best_doc

        cache[cache_key] = cnpj
        result.append(cnpj)
        if not cnpj:
            unresolved += 1
    return pd.Series(result, index=entries.index), unresolved


def _build_mrp_impact(
    materials: pd.DataFrame,
    entries: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    if entries.empty:
        empty_detail = pd.DataFrame(columns=[
            "data_pre_nota", "numero_nf", "cnpj", "fornecedor",
            "produto", "descricao", "prioridade", "ops", "data_cm",
            "data_nf", "fornecedor_validacao", "cr", "desc_cr", "natureza",
        ])
        empty_summary = pd.DataFrame(columns=[
            "data_nf", "data_pre_nota", "numero_nf", "cnpj", "fornecedor",
            "fornecedor_validacao", "fornecedor_codigo", "natureza", "cr", "desc_cr",
            "prioridade", "ops", "data_cm", "itens_impacto",
        ])
        return empty_detail, empty_summary, {"cnpj_nao_localizado": 0}

    material_priority = (
        materials.sort_values(["produto", "data_cm"], ascending=[True, True])
        .drop_duplicates("produto", keep="first")
        [["produto", "data_cm", "ops"]]
        .copy()
    )

    detail = entries.merge(
        material_priority,
        on="produto",
        how="left",
        validate="many_to_one",
    )
    detail["prioridade"] = detail["data_cm"].notna().map({True: "ALTA", False: "BAIXA"})
    detail["ops"] = detail["ops"].fillna("").astype(str)

    # O CNPJ continua disponível como dado auxiliar, mas não participa mais
    # da chave de vínculo entre Pré-notas e Impacto MRP.
    cnpj_series, unresolved = _supplier_cnpj_lookup(detail)
    detail["cnpj"] = cnpj_series.map(digits_only)

    detail["data_nf"] = detail.apply(
        lambda row: date_nf_key(row.get("data_pre_nota"), row.get("numero_nf")),
        axis=1,
    )
    # Resolver 9 mil fornecedores por similaridade A CADA LINHA do STSUP01
    # era custoso e redundante. Reutiliza o CNPJ recuperado pelo código,
    # e executa o fallback por nome apenas uma vez por nome distinto.
    _supplier_base = supplier_dataframe(st.session_state.suppliers)
    _master_names = (
        _supplier_base[_supplier_base["ativo"]]
        .drop_duplicates("cnpj", keep="first")
        .set_index("cnpj")["nome_padrao"].to_dict()
        if not _supplier_base.empty else {}
    )
    def _supplier_canonical(row):
        cnpj = digits_only(row.get("cnpj"))
        if cnpj in _master_names:
            return _master_names[cnpj]
        raw = str(row.get("fornecedor") or "").strip()
        # Não transformar fornecedor sem CNPJ em outro fornecedor apenas por
        # similaridade fuzzy: o XML fará a conferência da identidade fiscal.
        return raw
    detail["fornecedor_validacao"] = detail.apply(
        _supplier_canonical, axis=1
    )
    detail["_fornecedor_norm"] = detail["fornecedor_validacao"].map(
        supplier_validation_name
    )
    detail["_grupo_vinculo"] = detail.apply(
        lambda row: (
            f"{normalized_nf(row.get('numero_nf'))}|{row.get('_fornecedor_norm')}"
            if normalized_nf(row.get("numero_nf")) and row.get("_fornecedor_norm")
            else normalized_nf(row.get("numero_nf"))
        ),
        axis=1,
    )

    detail = detail[
        [
            "data_pre_nota", "numero_nf", "cnpj", "fornecedor",
            "fornecedor_validacao", "produto", "descricao", "prioridade",
            "ops", "data_cm", "data_nf", "_grupo_vinculo",
            "fornecedor_codigo", "cr", "desc_cr", "natureza", "tes",
        ]
    ].copy()

    summary_rows = []
    valid_groups = detail[
        detail["numero_nf"].map(normalized_nf).ne("")
        & detail["_grupo_vinculo"].ne("")
    ].copy()

    for group_key, group in valid_groups.groupby("_grupo_vinculo", sort=False):
        high = group[group["prioridade"].eq("ALTA")].copy()
        is_high = not high.empty
        oldest_cm = high["data_cm"].dropna().min() if is_high else None
        ops = _join_unique(high["ops"].tolist()) if is_high else ""
        natureza = _join_unique(
            group["natureza"].fillna("").astype(str).str.strip().tolist()
        )
        cr = _join_unique(
            group["cr"].fillna("").astype(str).str.strip().tolist()
        )
        desc_cr = _join_unique(
            group["desc_cr"].fillna("").astype(str).str.strip().tolist()
        )

        summary_rows.append({
            "data_nf": group["data_nf"].iloc[0],
            "data_pre_nota": group["data_pre_nota"].dropna().min(),
            "numero_nf": group["numero_nf"].iloc[0],
            "cnpj": group["cnpj"].iloc[0],
            "fornecedor": group["fornecedor"].iloc[0],
            "fornecedor_validacao": group["fornecedor_validacao"].iloc[0],
            "fornecedor_codigo": group["fornecedor_codigo"].iloc[0],
            "natureza": natureza,
            "cr": cr,
            "desc_cr": desc_cr,
            "prioridade": "ALTA" if is_high else "BAIXA",
            "ops": ops,
            "data_cm": oldest_cm,
            "itens_impacto": int(high["produto"].nunique()) if is_high else 0,
        })

    summary = pd.DataFrame(summary_rows)
    if not summary.empty:
        summary["_ord"] = summary["prioridade"].map({"ALTA": 0, "BAIXA": 1}).fillna(9)
        summary = summary.sort_values(
            ["_ord", "data_cm", "data_pre_nota", "numero_nf", "fornecedor_validacao"],
            ascending=[True, True, False, True, True],
            na_position="last",
        ).drop(columns="_ord").reset_index(drop=True)

    stats = {
        "cnpj_nao_localizado": unresolved,
        "linhas_detalhe": len(detail),
        "nfs_total": len(summary),
        "nfs_alta": int(summary["prioridade"].eq("ALTA").sum()) if not summary.empty else 0,
        "nfs_baixa": int(summary["prioridade"].eq("BAIXA").sum()) if not summary.empty else 0,
    }
    return detail, summary, stats


def render_mrp_priority_feed(key_prefix: str = "mrp", allow_feed: bool = True) -> None:
    show_flash("_flash_mrp")
    st.markdown("### Priorização por impacto no MRP")
    show_last_update("mrp")

    if allow_feed:
        st.write(
            "Carregue os dois relatórios. Antes do confronto, o aplicativo reduz as bases para somente "
            "os campos necessários: Materiais usa **B Projeto, C Produto e F Data CM**; Entradas/NFs usa "
            "**A, D, E, F, G, H, I, L, M e AE**. No relatório de NFs são mantidos apenas os últimos "
            "**30 dias** e são mantidos somente os registros cujo **TES NÃO seja um código de exatamente 3 dígitos** "
            "(na prática, normalmente TES em branco)."
        )

        material_file = st.file_uploader(
            "Relatório de Materiais",
            type=["xlsx", "xltx", "xls", "csv"],
            key=f"{key_prefix}_materials",
        )
        nf_file = st.file_uploader(
            "Relatório de NFs / STSUP01",
            type=["xlsx", "xltx", "xls", "csv"],
            key=f"{key_prefix}_entries",
        )

        can_validate = bool(material_file and nf_file)
        validate = st.button(
            "VALIDAR IMPACTO MRP",
            type="primary",
            use_container_width=True,
            disabled=not can_validate,
            key=f"{key_prefix}_process",
        )

        if validate:
            try:
                with st.spinner("Limpando os relatórios e montando a base de impacto MRP..."):
                    materials, mat_stats = _clean_mrp_materials_cached(
                        material_file.getvalue(),
                        material_file.name,
                    )
                    entries, nf_stats = _clean_mrp_nf_cached(
                        nf_file.getvalue(),
                        nf_file.name,
                        now_local().date().isoformat(),
                    )
                    detail, summary, impact_stats = _build_mrp_impact(materials, entries)

                    st.session_state.mrp_import_preview_detail = detail.copy()
                    st.session_state.mrp_import_preview_summary = summary.copy()
                    st.session_state.mrp_priority_stats = {
                        **mat_stats,
                        **nf_stats,
                        **impact_stats,
                    }
                    st.session_state.mrp_priority_files = (
                        material_file.name,
                        nf_file.name,
                    )

                set_flash(
                    "_flash_mrp",
                    "success" if not detail.empty else "warning",
                    (
                        f"Validação concluída: {len(detail)} linha(s) na tabela principal, "
                        f"{impact_stats['nfs_alta']} NF(s) em prioridade ALTA."
                        if not detail.empty
                        else "Os relatórios foram processados, mas a base final ficou vazia."
                    ),
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Falha ao validar impacto MRP: {exc}")

        preview = st.session_state.get("mrp_import_preview_detail")
        summary_preview = st.session_state.get("mrp_import_preview_summary")
        stats = st.session_state.get("mrp_priority_stats") or {}
        files_used = st.session_state.get("mrp_priority_files") or ()

        if isinstance(preview, pd.DataFrame) and not preview.empty:
            if files_used:
                st.caption(f"Carga validada: {files_used[0]} + {files_used[1]}")

            st.markdown("#### Conferência da carga")
            st.caption(
                f"Materiais: {stats.get('linhas_origem', 0)} linha(s) de origem. "
                f"Base de NFs após 30 dias + exclusão de TES com 3 dígitos: {stats.get('linhas_30_dias_tes', 0)} linha(s). "
                f"CNPJs não localizados pelo código do fornecedor: {stats.get('cnpj_nao_localizado', 0)}."
            )

            display = preview[
                [
                    "data_pre_nota", "numero_nf", "cnpj", "fornecedor",
                    "natureza", "cr", "desc_cr",
                    "produto", "descricao", "prioridade", "ops", "data_cm",
                ]
            ].copy()

            _setta_dataframe(
                display,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "data_pre_nota": st.column_config.DateColumn(
                        "DATA DA PRÉ-NOTA", format="DD/MM/YYYY"
                    ),
                    "numero_nf": "NF",
                    "cnpj": "CNPJ",
                    "fornecedor": st.column_config.TextColumn("FORNECEDOR", width="large"),
                    "natureza": st.column_config.TextColumn("NATUREZA", width="medium"),
                    "cr": st.column_config.TextColumn("CR", width="small"),
                    "desc_cr": st.column_config.TextColumn("DESC. CR", width="medium"),
                    "produto": "PRODUTO",
                    "descricao": st.column_config.TextColumn("DESCRIÇÃO", width="large"),
                    "prioridade": "PRIORIDADE",
                    "ops": st.column_config.TextColumn("OPS", width="large"),
                    "data_cm": st.column_config.DateColumn("DATA CM", format="DD/MM/YYYY"),
                },
            )

            if st.button(
                "CONFIRMAR E APLICAR CARGA",
                type="primary",
                use_container_width=True,
                key=f"{key_prefix}_confirm",
            ):
                st.session_state.mrp_impact_detail = preview.copy()
                st.session_state.mrp_ignored_records = []
                st.session_state.mrp_priority_summary = (
                    summary_preview.copy()
                    if isinstance(summary_preview, pd.DataFrame)
                    else pd.DataFrame()
                )

                summary = st.session_state.mrp_priority_summary
                high = (
                    summary[summary["prioridade"].eq("ALTA")].copy()
                    if not summary.empty
                    else pd.DataFrame()
                )

                # A NF é vinculada entre relatórios por número + fornecedor.
                # A prioridade MRP vem do confronto dos códigos de produto da NF
                # com os códigos presentes no relatório de peças/materiais.
                st.session_state.priority_date_nf_keys = set(
                    high.get("data_nf", pd.Series(dtype=str)).dropna().astype(str).tolist()
                )
                st.session_state.priority_nf_doc_keys = set()
                st.session_state.priority_nf_keys = set()
                st.session_state.priority_nf_numbers = set(
                    high.get("numero_nf", pd.Series(dtype=str)).dropna().astype(str).tolist()
                )

                if not st.session_state.analysis.empty:
                    st.session_state.analysis = apply_cross_checks(st.session_state.analysis)

                try:
                    persisted = persist_mrp_current()
                    if db.configured() and not bool(persisted.get("ok", False)):
                        raise RuntimeError(
                            "O Supabase não confirmou a gravação da carga MRP."
                        )
                except Exception as exc:
                    st.error(
                        "A carga foi validada, mas NÃO foi gravada no Supabase. "
                        f"A prévia foi mantida para nova tentativa. Detalhe: {exc}"
                    )
                    return

                st.session_state.mrp_import_preview_detail = pd.DataFrame()
                st.session_state.mrp_import_preview_summary = pd.DataFrame()
                set_flash(
                    "_flash_mrp",
                    "success",
                    (
                        f"Carga aplicada e gravada: {len(summary)} NF(s) avaliadas, "
                        f"{len(high)} em prioridade ALTA. "
                        f"Supabase: {int(persisted.get('resumo', len(summary)))} NF(s) no resumo atual."
                    ),
                )
                st.rerun()

        elif isinstance(st.session_state.get("mrp_priority_summary"), pd.DataFrame) and not st.session_state.mrp_priority_summary.empty:
            st.success(
                f"Carga MRP atual aplicada: {len(st.session_state.mrp_priority_summary)} NF(s) avaliadas."
            )
        else:
            st.info("Nenhuma carga de impacto MRP confirmada nesta sessão.")

    else:
        summary = st.session_state.get("mrp_priority_summary")
        if not isinstance(summary, pd.DataFrame) or summary.empty:
            st.info(
                "Nenhuma carga de impacto MRP aplicada. "
                "Alimente em Processamento de arquivos → Alimentação."
            )
            return

        st.caption(
            "Acompanhamento da carga aplicada em Processamento de arquivos → Alimentação."
        )

        show = summary.copy()

        # Na visão operacional, prioridade BAIXA não precisa exibir dados de
        # necessidade MRP. Mantemos os valores internos intactos e criamos
        # colunas apenas de exibição para que Streamlit não mostre "None".
        low_mask = show["prioridade"].fillna("").astype(str).str.upper().eq("BAIXA")
        show.loc[low_mask, "ops"] = ""

        show["data_cm_exibicao"] = show["data_cm"].map(
            lambda value: (
                normalized_business_date(value).strftime("%d/%m/%Y")
                if normalized_business_date(value)
                else ""
            )
        )
        show["itens_impacto_exibicao"] = show["itens_impacto"].map(
            lambda value: (
                ""
                if value is None or pd.isna(value)
                else str(int(value))
                if str(value).replace(".", "", 1).isdigit()
                else str(value)
            )
        )

        show.loc[low_mask, "data_cm_exibicao"] = ""
        show.loc[low_mask, "itens_impacto_exibicao"] = ""

        visible_cols = [
            "data_pre_nota",
            "numero_nf",
            "fornecedor",
            "natureza",
            "cr",
            "desc_cr",
            "prioridade",
            "ops",
            "data_cm_exibicao",
            "itens_impacto_exibicao",
            "fornecedor_validacao",
        ]

        _setta_dataframe(
            show[visible_cols],
            use_container_width=True,
            hide_index=True,
            column_config={
                "data_pre_nota": st.column_config.DateColumn("Data pré-nota", format="DD/MM/YYYY"),
                "numero_nf": "NF",
                "fornecedor": st.column_config.TextColumn("FORNECEDOR", width="large"),
                "natureza": st.column_config.TextColumn("Natureza", width="medium"),
                "cr": st.column_config.TextColumn("CR", width="small"),
                "desc_cr": st.column_config.TextColumn("Desc. CR", width="medium"),
                "prioridade": "Prioridade",
                "ops": st.column_config.TextColumn("OPs", width="large"),
                "data_cm_exibicao": st.column_config.TextColumn("DATA CM"),
                "itens_impacto_exibicao": st.column_config.TextColumn("Itens impacto"),
                "fornecedor_validacao": st.column_config.TextColumn(
                    "Fornecedor validado",
                    width="large",
                ),
            },
        )

        ignored_records = st.session_state.get("mrp_ignored_records") or []
        if ignored_records:
            with st.expander(
                f"NFs desconsideradas nesta carga ({len(ignored_records)})",
                expanded=False,
            ):
                ignored_df = pd.DataFrame(ignored_records)
                _setta_dataframe(
                    ignored_df,
                    use_container_width=True,
                    hide_index=True,
                    column_config={
                        "data_pre_nota": st.column_config.DateColumn(
                            "Data",
                            format="DD/MM/YYYY",
                        ),
                        "numero_nf": "NF",
                        "fornecedor": st.column_config.TextColumn(
                            "FORNECEDOR",
                            width="large",
                        ),
                        "prioridade": "Prioridade anterior",
                        "data_cm": st.column_config.DateColumn(
                            "DATA CM",
                            format="DD/MM/YYYY",
                        ),
                        "desconsiderada_em": "Desconsiderada em",
                    },
                )

        pre = st.session_state.pre_notes.copy()
        if isinstance(pre, pd.DataFrame) and not pre.empty:
            comparison_rows = []
            for idx, row in summary.iterrows():
                match = match_mrp_to_pre_note(row, pre)
                comparison_rows.append({
                    "_idx": idx,
                    "situacao_vinculo": match["situacao"],
                    "score_fornecedor": match["score_fornecedor"],
                    "correspondente": bool(match["matched"]),
                })

            comparison = pd.DataFrame(comparison_rows).set_index("_idx")
            checked_summary = summary.join(comparison)
            missing_pre = checked_summary[
                ~checked_summary["correspondente"].fillna(False).astype(bool)
            ].copy()

            if not missing_pre.empty:
                st.warning(
                    f"{len(missing_pre)} NF(s) do Impacto MRP não tiveram correspondência segura "
                    "na lista de pré-notas. O confronto usa Data + NF e valida o nome do fornecedor."
                )
                missing_pre["_mrp_key"] = missing_pre.apply(
                    mrp_row_key,
                    axis=1,
                )

                add_view = missing_pre[
                    [
                        "_mrp_key",
                        "data_pre_nota",
                        "numero_nf",
                        "cnpj",
                        "fornecedor",
                        "prioridade",
                        "data_cm",
                        "situacao_vinculo",
                        "score_fornecedor",
                    ]
                ].copy()
                missing_select_all = st.checkbox(
                    "Marcar / desmarcar todas as NFs desta tratativa",
                    value=True,
                    key=f"{key_prefix}_missing_pre_select_all",
                )
                add_view.insert(
                    0,
                    "Selecionar",
                    bool(missing_select_all),
                )

                st.caption(
                    "Todas vêm marcadas por padrão. Desmarque apenas as NFs que não receberão a ação."
                )

                edited = _setta_data_editor(
                    add_view,
                    use_container_width=True,
                    hide_index=True,
                    disabled=[
                        x for x in add_view.columns if x != "Selecionar"
                    ],
                    key=f"{key_prefix}_missing_pre_editor",
                    column_config={
                        "_mrp_key": None,
                        "Selecionar": st.column_config.CheckboxColumn(
                            "Selecionar",
                            help="Marque as NFs que receberão a ação escolhida abaixo.",
                        ),
                        "data_pre_nota": st.column_config.DateColumn(
                            "Data",
                            format="DD/MM/YYYY",
                        ),
                        "numero_nf": "NF",
                        "cnpj": "CNPJ",
                        "fornecedor": st.column_config.TextColumn(
                            "FORNECEDOR",
                            width="large",
                        ),
                        "prioridade": "Prioridade",
                        "data_cm": st.column_config.DateColumn(
                            "DATA CM",
                            format="DD/MM/YYYY",
                        ),
                        "situacao_vinculo": st.column_config.TextColumn(
                            "Situação do vínculo",
                            width="large",
                        ),
                        "score_fornecedor": st.column_config.NumberColumn(
                            "ADERÊNCIA FORNECEDOR",
                            format="%d%%",
                        ),
                    },
                )

                selected = edited[
                    edited["Selecionar"].fillna(False).astype(bool)
                ].copy()

                action = st.selectbox(
                    "Ação para as NFs selecionadas",
                    options=[
                        "Escolha uma ação",
                        "Adicionar às Pré-notas pendentes",
                        "Desconsiderar do Impacto MRP",
                    ],
                    key=f"{key_prefix}_missing_pre_action",
                )

                if st.button(
                    "APLICAR AÇÃO NAS SELECIONADAS",
                    type="primary",
                    use_container_width=True,
                    disabled=(
                        selected.empty
                        or action == "Escolha uma ação"
                    ),
                    key=f"{key_prefix}_apply_missing_pre_action",
                ):
                    if action == "Adicionar às Pré-notas pendentes":
                        additions = []
                        for _, row in selected.iterrows():
                            additions.append({
                                "data_pre_nota": normalized_business_date(
                                    row["data_pre_nota"]
                                ),
                                "numero_nf": normalized_nf(row["numero_nf"]),
                                "cnpj": digits_only(row["cnpj"]),
                                "fornecedor": str(
                                    row["fornecedor"] or ""
                                ).strip(),
                                "status": "Pré-nota lançada",
                                "origem": "Impacto MRP / Protheus",
                            })

                        updated = pd.concat(
                            [
                                st.session_state.pre_notes,
                                pd.DataFrame(additions),
                            ],
                            ignore_index=True,
                            sort=False,
                        )
                        updated["_nf_key"] = updated["numero_nf"].map(normalized_nf)
                        updated["_supplier_norm"] = updated.apply(
                            lambda row: supplier_validation_name(
                                pre_supplier_name(row)
                            ),
                            axis=1,
                        )
                        updated = (
                            updated.sort_index()
                            .drop_duplicates(
                                ["_nf_key", "_supplier_norm"],
                                keep="last",
                            )
                            .drop(
                                columns=[
                                    "_nf_key",
                                    "_supplier_norm",
                                ],
                                errors="ignore",
                            )
                            .reset_index(drop=True)
                        )
                        st.session_state.pre_notes = updated
                        persist_pre_notes_current("Impacto MRP / Protheus")

                        set_flash(
                            "_flash_mrp",
                            "success",
                            (
                                f"{len(additions)} NF(s) adicionada(s) "
                                "à lista de Pré-notas pendentes e gravada(s) no Supabase."
                            ),
                        )
                        st.rerun()

                    if action == "Desconsiderar do Impacto MRP":
                        _register_excluded_nfs(
                            selected.get("numero_nf", pd.Series(dtype=str)).tolist(),
                            reason="Desconsiderada do Impacto MRP",
                            source="MRP",
                        )
                        ignore_keys = set(
                            selected["_mrp_key"]
                            .fillna("")
                            .astype(str)
                            .loc[lambda s: s.ne("")]
                            .tolist()
                        )

                        current_summary = (
                            st.session_state.mrp_priority_summary.copy()
                        )
                        current_summary["_mrp_key"] = (
                            current_summary.apply(
                                mrp_row_key,
                                axis=1,
                            )
                        )

                        ignored_rows = current_summary[
                            current_summary["_mrp_key"].isin(ignore_keys)
                        ].copy()

                        if ignored_rows.empty:
                            st.error(
                                "Nenhuma NF selecionada foi localizada "
                                "na carga atual. Recarregue a página e tente novamente."
                            )
                        else:
                            st.session_state.mrp_priority_summary = (
                                current_summary[
                                    ~current_summary["_mrp_key"].isin(
                                        ignore_keys
                                    )
                                ]
                                .drop(
                                    columns="_mrp_key",
                                    errors="ignore",
                                )
                                .reset_index(drop=True)
                            )

                            current_detail = st.session_state.get(
                                "mrp_impact_detail"
                            )
                            if (
                                isinstance(current_detail, pd.DataFrame)
                                and not current_detail.empty
                            ):
                                current_detail = current_detail.copy()
                                current_detail["_mrp_key"] = (
                                    current_detail.apply(
                                        mrp_row_key,
                                        axis=1,
                                    )
                                )
                                st.session_state.mrp_impact_detail = (
                                    current_detail[
                                        ~current_detail["_mrp_key"].isin(
                                            ignore_keys
                                        )
                                    ]
                                    .drop(
                                        columns="_mrp_key",
                                        errors="ignore",
                                    )
                                    .reset_index(drop=True)
                                )

                            ignored_log = list(
                                st.session_state.get(
                                    "mrp_ignored_records"
                                )
                                or []
                            )
                            for _, row in ignored_rows.iterrows():
                                ignored_log.append({
                                    "data_pre_nota": row.get(
                                        "data_pre_nota"
                                    ),
                                    "numero_nf": normalized_nf(
                                        row.get("numero_nf")
                                    ),
                                    "fornecedor": str(
                                        row.get("fornecedor") or ""
                                    ).strip(),
                                    "prioridade": str(
                                        row.get("prioridade") or ""
                                    ).strip(),
                                    "data_cm": row.get("data_cm"),
                                    "desconsiderada_em": (
                                        now_local().isoformat(
                                            timespec="seconds"
                                        )
                                    ),
                                })
                            st.session_state.mrp_ignored_records = (
                                ignored_log
                            )

                            remaining = (
                                st.session_state.mrp_priority_summary
                            )
                            high = (
                                remaining[
                                    remaining["prioridade"].eq("ALTA")
                                ].copy()
                                if not remaining.empty
                                else pd.DataFrame()
                            )

                            st.session_state.priority_date_nf_keys = set(
                                high.get(
                                    "data_nf",
                                    pd.Series(dtype=str),
                                )
                                .dropna()
                                .astype(str)
                                .tolist()
                            )
                            st.session_state.priority_nf_numbers = set(
                                high.get(
                                    "numero_nf",
                                    pd.Series(dtype=str),
                                )
                                .dropna()
                                .astype(str)
                                .tolist()
                            )
                            st.session_state.priority_nf_doc_keys = set()
                            st.session_state.priority_nf_keys = set()

                            if not st.session_state.analysis.empty:
                                st.session_state.analysis = (
                                    apply_cross_checks(
                                        st.session_state.analysis
                                    )
                                )

                            persist_mrp_current()

                            set_flash(
                                "_flash_mrp",
                                "success",
                                (
                                    f"{len(ignored_rows)} NF(s) "
                                    "desconsiderada(s) da carga atual de Impacto MRP "
                                    "e a base persistida foi atualizada."
                                ),
                            )
                            st.rerun()


def match_document_to_pre_note(
    document_row: pd.Series | dict,
    min_supplier_score: int = 82,
    pre_notes: pd.DataFrame | None = None,
) -> dict:
    frame = (
        pre_notes
        if isinstance(pre_notes, pd.DataFrame)
        else st.session_state.pre_notes
    )
    result = {
        "matched": False,
        "situacao": "PRÉ-NOTA NÃO LOCALIZADA",
        "score_fornecedor": 0,
        "row": None,
    }
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return result

    nf = normalized_nf(document_row.get("numero_nf"))
    if not nf:
        result["situacao"] = "NF INVÁLIDA"
        return result

    candidates = frame[
        frame["numero_nf"].map(normalized_nf).eq(nf)
    ].copy()
    if candidates.empty:
        return result

    doc_cnpj = digits_only(
        document_row.get("cnpj_fornecedor")
        or document_row.get("cnpj")
    )

    # O CNPJ é o vínculo mais forte quando existe nos dois lados. Isso é
    # especialmente importante para NFs adicionadas pela análise do MRP.
    if len(doc_cnpj) == 14 and "cnpj" in candidates.columns:
        candidate_cnpj = candidates["cnpj"].map(digits_only)
        exact_cnpj = candidates[candidate_cnpj.eq(doc_cnpj)].copy()
        if len(exact_cnpj) == 1:
            best = exact_cnpj.iloc[0]
            result.update(
                matched=True,
                situacao="OK - CNPJ EXATO",
                score_fornecedor=100,
                row=best.to_dict(),
            )
            return result
        if len(exact_cnpj) > 1:
            candidates = exact_cnpj
        else:
            # Se documento e pré-nota possuem CNPJ completo e eles divergem,
            # não permitimos que similaridade de nome force uma associação.
            known_candidate_cnpjs = {
                value for value in candidate_cnpj.tolist()
                if len(value) == 14
            }
            if known_candidate_cnpjs:
                result["situacao"] = "CNPJ DIVERGENTE"
                result["score_fornecedor"] = 0
                return result

    supplier_names = [
        str(document_row.get("fornecedor_padrao") or "").strip(),
        str(document_row.get("fornecedor_lido") or "").strip(),
    ]
    supplier_names = [name for name in supplier_names if name]

    candidates["_supplier_pre"] = candidates.apply(
        pre_supplier_name,
        axis=1,
    )

    if supplier_names:
        candidates["_score_supplier"] = candidates["_supplier_pre"].map(
            lambda pre_name: max(
                [
                    supplier_similarity(pre_name, doc_name)
                    for doc_name in supplier_names
                ]
                or [0]
            )
        )
    else:
        candidates["_score_supplier"] = 0

    candidates = candidates.sort_values(
        "_score_supplier",
        ascending=False,
    )

    best = candidates.iloc[0]
    best_score = int(best["_score_supplier"])

    # Para NF única, o número continua sendo a chave principal. Quando o
    # CNPJ lido do PDF divergir, um fornecedor fortemente aderente pode validar
    # o vínculo e evita perder a NF por uma leitura incorreta do documento.
    if len(candidates) == 1:
        candidate_cnpj = digits_only(best.get("cnpj"))
        if doc_cnpj and candidate_cnpj and doc_cnpj != candidate_cnpj:
            if best_score >= 88:
                result.update(
                    matched=True,
                    situacao=(
                        "OK - NF ÚNICA / FORNECEDOR CONFIRMADO "
                        "(CNPJ LIDO DIVERGENTE)"
                    ),
                    score_fornecedor=best_score,
                    row=best.to_dict(),
                )
                return result
            result["situacao"] = "CNPJ DIVERGENTE"
            result["score_fornecedor"] = best_score
            return result

        if not candidate_cnpj or not doc_cnpj:
            # Não vincular NF de outro fornecedor apenas pelo número:
            # a confirmação de nome é obrigatória quando falta CNPJ.
            if best_score < 88:
                result["situacao"] = (
                    "NF ENCONTRADA, MAS FORNECEDOR NÃO CONFIRMADO"
                )
                result["score_fornecedor"] = best_score
                return result
            result.update(
                matched=True,
                situacao="OK - NF ÚNICA / FORNECEDOR CONFERIDO",
                score_fornecedor=best_score,
                row=best.to_dict(),
            )
            return result

    if not supplier_names:
        result["situacao"] = "FORNECEDOR DO DOCUMENTO NÃO LOCALIZADO"
        return result

    if best_score < min_supplier_score:
        result["situacao"] = "FORNECEDOR DIVERGENTE"
        result["score_fornecedor"] = best_score
        return result

    strong_candidates = candidates[
        candidates["_score_supplier"] >= min_supplier_score
    ].copy()

    if len(strong_candidates) > 1:
        strong_dates = {
            normalized_business_date(value)
            for value in strong_candidates["data_pre_nota"].tolist()
            if normalized_business_date(value) is not None
        }
        if len(strong_dates) > 1:
            result["situacao"] = "CORRESPONDÊNCIA AMBÍGUA ENTRE DATAS"
            result["score_fornecedor"] = best_score
            return result

    if len(candidates) > 1:
        second = candidates.iloc[1]
        second_score = int(second["_score_supplier"])
        if (
            supplier_validation_name(best.get("_supplier_pre"))
            != supplier_validation_name(second.get("_supplier_pre"))
            and second_score >= min_supplier_score
            and best_score - second_score <= 3
        ):
            result["situacao"] = "CORRESPONDÊNCIA AMBÍGUA"
            result["score_fornecedor"] = best_score
            return result

    result.update(
        matched=True,
        situacao="OK",
        score_fornecedor=best_score,
        row=best.to_dict(),
    )
    return result


def operational_fields_from_nf_load(
    pre_row: pd.Series | dict | None,
    document_row: pd.Series | dict,
    min_supplier_score: int = 0,
) -> dict:
    """Busca Natureza, CR e Desc. CR por NF e fornecedor na carga STSUP01/MRP."""
    result = {
        "natureza": "",
        "cr": "",
        "desc_cr": "",
        "source": "CARGA DE NFs NÃO DISPONÍVEL",
    }

    detail = st.session_state.get("mrp_impact_detail")
    if not isinstance(detail, pd.DataFrame) or detail.empty:
        return result

    nf = normalized_nf(
        document_row.get("numero_nf")
        or (pre_row.get("numero_nf") if pre_row else "")
    )
    if not nf:
        result["source"] = "NF INVÁLIDA"
        return result

    candidates = detail[
        detail["numero_nf"].map(normalized_nf).eq(nf)
    ].copy()
    if candidates.empty:
        result["source"] = "NF NÃO LOCALIZADA NA CARGA"
        return result

    supplier_names = []
    if pre_row:
        supplier_names.append(pre_supplier_name(pre_row))
    supplier_names.extend([
        str(document_row.get("fornecedor_padrao") or "").strip(),
        str(document_row.get("fornecedor_lido") or "").strip(),
    ])
    supplier_names = [name for name in supplier_names if name]

    if "fornecedor" in candidates.columns and supplier_names:
        candidates["_supplier_norm"] = candidates["fornecedor"].map(
            supplier_validation_name
        )
        supplier_norms = [
            supplier_validation_name(name)
            for name in supplier_names
            if supplier_validation_name(name)
        ]

        if supplier_norms:
            exact = candidates[
                candidates["_supplier_norm"].isin(supplier_norms)
            ].copy()
            if not exact.empty:
                candidates = exact
                result["source"] = "CARGA NF - FORNECEDOR IDÊNTICO"
            else:
                candidates["_op_supplier_score"] = candidates["fornecedor"].map(
                    lambda value: max(
                        [supplier_similarity(value, name) for name in supplier_names]
                        or [0]
                    )
                )
                best_score = int(
                    candidates["_op_supplier_score"].max()
                )
                candidates = candidates[
                    candidates["_op_supplier_score"].eq(best_score)
                ].copy()
                result["source"] = "CARGA NF - FORNECEDOR MAIS SEMELHANTE"
        else:
            result["source"] = "CARGA NF - NF ÚNICA"
    else:
        result["source"] = "CARGA NF - NF ÚNICA"

    def unique_join(column: str) -> str:
        if column not in candidates.columns:
            return ""
        values = (
            candidates[column]
            .fillna("")
            .astype(str)
            .str.strip()
        )
        values = values[
            values.ne("")
            & ~values.str.upper().isin({"NAN", "NONE", "NULL"})
        ]
        return _join_unique(values.tolist())

    result["natureza"] = unique_join("natureza").upper()
    result["cr"] = unique_join("cr")
    result["desc_cr"] = unique_join("desc_cr")

    if not result["natureza"]:
        result["source"] = "NATUREZA NÃO INFORMADA NA CARGA"

    return result


def nature_from_nf_load(
    pre_row: pd.Series | dict | None,
    document_row: pd.Series | dict,
    min_supplier_score: int = 82,
) -> tuple[str, str]:
    fields = operational_fields_from_nf_load(
        pre_row,
        document_row,
        min_supplier_score=min_supplier_score,
    )
    return fields["natureza"], fields["source"]



def company_sigla_from_document(
    destinatario: object = "",
    cnpj_destinatario: object = "",
    text: object = "",
) -> str:
    """Retorna a sigla operacional SETTA a partir do destinatário do documento."""
    source = normalize_text(
        " ".join(
            value
            for value in [
                str(destinatario or "").strip(),
                str(text or "").strip(),
            ]
            if value
        )
    )

    if any(token in source for token in [
        "ASTEC",
        "ASSISTENCIA TECNICA",
        "ASSISTENCIA TECNICA SETTA",
    ]):
        return "STA"

    if any(token in source for token in [
        "ENGENHARIA",
        "SETTA ENGENHARIA",
    ]):
        return "SEE"

    if any(token in source for token in [
        "ENERGY",
        "SETTA ENERGY",
        "ENERGIA",
    ]):
        return "SEN"

    _ = digits_only(cnpj_destinatario)
    return ""


def company_sigla_from_pdf_text(text: object) -> str:
    """Lê somente a região do destinatário para evitar confundir o emitente."""
    raw = str(text or "")
    normalized = normalize_text(raw)

    start = normalized.find("DESTINATARIO/REMETENTE")
    if start < 0:
        start = normalized.find("DESTINATARIO")

    if start >= 0:
        end_candidates = [
            normalized.find(marker, start + 10)
            for marker in [
                "FATURA",
                "DUPLICATA",
                "CALCULO DO IMPOSTO",
                "TRANSPORTADOR",
                "DADOS DOS PRODUTOS",
            ]
        ]
        end_candidates = [value for value in end_candidates if value > start]
        end = min(end_candidates) if end_candidates else min(len(raw), start + 2500)
        scope = raw[start:end]
    else:
        scope = raw[:3500]

    return company_sigla_from_document(text=scope)


def nf_package_class(natureza: object) -> str:
    """EPI GERA ESTOQUE é uma ramificação operacional de matéria-prima."""
    value = normalize_text(natureza)
    return "MP" if (
        "MATERIA PRIMA" in value or "EPI GERA ESTOQUE" in value
    ) else "UC"


def apply_cross_checks(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df

    out = df.copy()
    mrp_summary = st.session_state.get("mrp_priority_summary")
    if not isinstance(mrp_summary, pd.DataFrame):
        mrp_summary = pd.DataFrame()

    priority_flags = []
    priority_base_flags = []
    priority_manual_flags = []
    pre_status = []
    pre_dates = []
    pre_link_status = []
    pre_supplier_scores = []
    resolved_natures = []
    nature_sources = []
    resolved_crs = []
    resolved_desc_crs = []

    for _, row in out.iterrows():
        pre_match = match_document_to_pre_note(row)
        pre_row = pre_match.get("row") if pre_match.get("matched") else None

        if pre_row:
            mrp_match = match_pre_note_to_mrp(pre_row, mrp_summary)
        else:
            mrp_match = {
                "matched": False,
                "situacao": pre_match.get("situacao") or "PRÉ-NOTA NÃO LOCALIZADA",
                "score_fornecedor": pre_match.get("score_fornecedor") or 0,
                "row": None,
            }

        mrp_row = mrp_match.get("row") if mrp_match.get("matched") else None
        priority_base = bool(
            mrp_row
            and str(mrp_row.get("prioridade") or "").upper() == "ALTA"
        )
        priority_manual = bool(row.get("prioridade_manual", False))
        priority = bool(priority_base or priority_manual)

        current_nature = str(row.get("natureza") or "").strip().upper()
        nature_source = str(row.get("natureza_origem") or "").strip()
        current_cr = str(row.get("cr") or "").strip()
        current_desc_cr = str(row.get("desc_cr") or "").strip()

        operational = operational_fields_from_nf_load(
            pre_row,
            row,
        )
        if operational.get("natureza") and not current_nature:
            current_nature = str(operational["natureza"]).strip().upper()
            nature_source = str(operational.get("source") or "CARGA NF")
        if operational.get("cr"):
            current_cr = str(operational["cr"]).strip()
        if operational.get("desc_cr"):
            current_desc_cr = str(operational["desc_cr"]).strip()

        priority_flags.append(priority)
        priority_base_flags.append(priority_base)
        priority_manual_flags.append(priority_manual)
        pre_status.append(str(pre_row.get("status") or "") if pre_row else "")
        pre_dates.append(pre_row.get("data_pre_nota") if pre_row else None)
        pre_link_status.append(str(mrp_match.get("situacao") or ""))
        pre_supplier_scores.append(
            int(
                mrp_match.get("score_fornecedor")
                or pre_match.get("score_fornecedor")
                or 0
            )
        )
        resolved_natures.append(current_nature)
        nature_sources.append(nature_source)
        resolved_crs.append(current_cr)
        resolved_desc_crs.append(current_desc_cr)

    out["prioridade_mrp"] = priority_flags
    out["prioridade_mrp_base"] = priority_base_flags
    out["prioridade_manual"] = priority_manual_flags
    out["pre_nota_status"] = pre_status
    out["pre_nota_em"] = pre_dates
    out["vinculo_mrp_status"] = pre_link_status
    out["vinculo_fornecedor_score"] = pre_supplier_scores
    out["natureza"] = resolved_natures
    out["natureza_origem"] = nature_sources
    out["cr"] = resolved_crs
    out["desc_cr"] = resolved_desc_crs
    return out


def _cte_zip_readiness() -> dict:
    """Reconcilia o CT-e do banco antes de autorizar geração final.

    Um CT-e que referencia uma NF selecionada não pode desaparecer
    silenciosamente do pacote. Só é dispensado com prova de tomador
    fora do escopo SETTA; documentos com falha permanecem pendentes.
    """
    stats = st.session_state.get("nf_xml_auto_stats") or {}
    expected = {
        digits_only(key)
        for key in (stats.get("cte_expected_keys") or [])
        if len(digits_only(key)) == 44
    }
    linked = {
        digits_only(item.get("chave_cte"))
        for item in (st.session_state.get("cte_links") or [])
        if len(digits_only(item.get("chave_cte"))) == 44
    }
    excluded = {
        digits_only(item.get("chave_cte"))
        for item in (st.session_state.get("cte_ignored_non_setta") or [])
        if len(digits_only(item.get("chave_cte"))) == 44
    }
    missing = sorted(expected - linked - excluded)
    errors = []
    if (
        st.session_state.get("nf_stage2_search_started")
        and stats
        and int(stats.get("match_version") or 0) < 2
    ):
        errors.append(
            "A consulta XML foi feita com uma versão anterior da biblioteca. "
            "Volte à etapa 2 e clique em RECONSULTAR DOCUMENTOS NO BANCO."
        )
    if missing:
        errors.append(
            f"{len(missing)} CT-e(s) encontrados na biblioteca ainda não "
            "foram vinculados nem dispensados por tomador externo. "
            "Reconsulte os documentos na etapa 2 e confira as exceções."
        )
    if expected and int(stats.get("download_errors") or 0):
        errors.append(
            "Houve falha na recuperação de XMLs. Reconsulte antes de "
            "gerar o lote para não deixar CT-es de fora."
        )
    return {
        "expected": len(expected),
        "linked": len(expected & linked) if expected else len(linked),
        "excluded": len(expected & excluded),
        "missing": missing,
        "errors": errors,
    }


def _current_nf_zip_signature(
    snapshot_rows: list[dict] | None = None,
    work_rows: list[dict] | None = None,
    ctes: list[dict] | None = None,
) -> str:
    """Detecta se a seleção, NFs ou vínculos mudaram após criar o ZIP."""
    if snapshot_rows is None:
        frozen = selected_pending_pre_notes()
        snapshot_rows = [
            {**r, "_selection_key": flow_nf_key(r)}
            for r in frozen.to_dict("records")
        ] if not frozen.empty else []
    if work_rows is None:
        work = st.session_state.get("analysis")
        work_rows = [
            {**r, "_selection_key": flow_nf_key({
                "numero_nf": r.get("numero_nf"),
                "fornecedor": r.get("pre_nota_fornecedor"),
            })}
            for r in work.to_dict("records")
        ] if isinstance(work, pd.DataFrame) and not work.empty else []
    if ctes is None:
        ctes = list(st.session_state.get("cte_links") or [])
    selected = sorted(str(x) for x in st.session_state.get("nf_selected_flow_keys") or [])
    concise = {
        "selecionadas": selected,
        "snapshot": sorted(
            (str(r.get("_selection_key") or ""), str(r.get("cnpj") or ""))
            for r in snapshot_rows
        ),
        "documentos": sorted(
            (str(r.get("_selection_key") or ""), str(r.get("chave_nfe") or ""),
             str(r.get("file_id") or ""), str(r.get("nome_sugerido") or ""),
             str(r.get("prioridade_mrp") or ""))
            for r in work_rows
        ),
        "ctes": sorted(
            (str(c.get("chave_cte") or c.get("cte_id") or ""),
             tuple(sorted(str(k) for k in c.get("refs_nfe") or [])),
             tuple(sorted(str(k) for k in c.get("linked_file_ids") or [])))
            for c in ctes
        ),
        "remessas_sem_pre_nota": sorted(
            (key, hashlib.sha256(aux.get("bytes") or b"").hexdigest())
            for key, aux in (st.session_state.get("cte_auxiliary_remessas") or {}).items()
        ),
    }
    return hashlib.sha256(
        json.dumps(concise, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _expire_stale_nf_zip() -> bool:
    if not st.session_state.get("zip_outputs"):
        return False
    audit = st.session_state.get("last_generation_audit") or {}
    signature = audit.get("batch_signature")
    if signature and signature == _current_nf_zip_signature():
        return False
    # Arquivos gerados com lógica antiga não podem permanecer disponíveis após
    # a atualização. Tampouco downloads de uma seleção recém-modificada.
    st.session_state.zip_outputs = {}
    st.session_state.last_generation_audit = {}
    return True


def make_zip_outputs(df: pd.DataFrame):
    cte_status = _cte_zip_readiness()
    if cte_status["errors"]:
        raise ValueError(" | ".join(cte_status["errors"]))
    # Última barreira: a grade pode conter documentos de uma seleção anterior,
    # ainda que mostre uma contagem aparentemente correta.
    frozen = st.session_state.get("nf_stage2_batch_snapshot")
    active = set(st.session_state.get("nf_selected_flow_keys") or set())
    frozen_keys = set(st.session_state.get("nf_stage2_batch_keys") or set())
    if active != frozen_keys or not isinstance(frozen, pd.DataFrame):
        raise ValueError(
            "LOTE BLOQUEADO: seleção alterada depois da conferência. "
            "Volte à Etapa 2 e reanalise as NFs."
        )
    selected_snapshot = selected_pending_pre_notes()
    if selected_snapshot.empty:
        raise ValueError("LOTE BLOQUEADO: seleção congelada indisponível.")
    marked_snapshot = selected_snapshot.copy()
    marked_snapshot["_selection_key"] = marked_snapshot.apply(flow_nf_key, axis=1)
    marked_work = df.copy()
    marked_work["_selection_key"] = marked_work.apply(
        lambda row: flow_nf_key({
            "numero_nf": row.get("numero_nf"),
            "fornecedor": row.get("pre_nota_fornecedor"),
        }), axis=1,
    )
    validated_auxiliary = dict(st.session_state.get("cte_auxiliary_remessas") or {})
    validate_batch_selection(
        active,
        marked_snapshot.to_dict("records"),
        marked_work.to_dict("records"),
        st.session_state.get("pdfs") or {},
        list(st.session_state.get("cte_links") or []),
        validated_auxiliary,
    )
    outputs: dict[str, bytes] = {}
    manifest: list[dict] = []
    batch = f"NF-{now_local():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:5].upper()}"
    operator = ""
    processed_at = now_local().isoformat(timespec="seconds")
    date_label = now_local().strftime("%d.%m")

    work = df.copy()
    work["empresa_sigla"] = (
        work.get("empresa_sigla", pd.Series("", index=work.index))
        .fillna("")
        .astype(str)
        .str.upper()
        .str.strip()
    )
    work["pacote"] = work["natureza"].map(nf_package_class)

    invalid_company = work[
        ~work["empresa_sigla"].isin({"SEN", "SEE", "STA"})
    ].copy()
    if not invalid_company.empty:
        nfs = ", ".join(
            invalid_company["numero_nf"]
            .fillna("")
            .astype(str)
            .tolist()
        )
        raise ValueError(
            "Não foi possível identificar a empresa destinatária "
            f"(SEN/SEE/STA) para: {nfs}."
        )

    # NF-e: um ZIP por empresa e classe MP/UC.
    for (company, package), group in work.groupby(
        ["empresa_sigla", "pacote"],
        dropna=False,
        sort=True,
    ):
        buffer = io.BytesIO()
        used_paths = set()

        with zipfile.ZipFile(
            buffer,
            "w",
            compression=zipfile.ZIP_DEFLATED,
        ) as archive:
            if package == "MP":
                # Mantém a estrutura fixa solicitada, mesmo que uma pasta fique vazia.
                archive.writestr("URGENTES/", b"")
                archive.writestr("NORMAIS/", b"")

            for _, row in group.iterrows():
                item = st.session_state.pdfs.get(str(row.file_id))
                final_name = str(row.nome_sugerido or "").strip()
                nature = str(row.get("natureza") or "").strip().upper()

                if not item:
                    raise ValueError(
                        f"PDF original indisponível: {row.arquivo_original}"
                    )
                if not final_name:
                    raise ValueError(
                        f"Nome final vazio para a NF {row.numero_nf}."
                    )
                parsed_due = parse_operational_due_date(row.get("vencimento"))
                expected_name = build_final_name(
                    parsed_due, row.get("numero_nf"), row.get("fornecedor_padrao")
                )
                if not parsed_due or final_name != expected_name:
                    raise ValueError(
                        f"NF {row.numero_nf}: vencimento divergente do nome do arquivo. "
                        "Volte à Etapa 2 e confirme a data no formato DD/MM/AAAA."
                    )

                if package == "MP":
                    folder = (
                        "URGENTES"
                        if bool(row.get("prioridade_mrp"))
                        else "NORMAIS"
                    )
                    archive_path = f"{folder}/{final_name}"
                else:
                    archive_path = final_name

                if archive_path in used_paths:
                    raise ValueError(
                        f"Nome final duplicado no pacote: {archive_path}"
                    )
                used_paths.add(archive_path)

                data_chegada = (
                    normalized_business_date(row.get("pre_nota_em"))
                    or normalized_business_date(row.get("pre_nota_data"))
                )
                recebedor = str(
                    row.get("pre_nota_recebedor")
                    or row.get("recebedor")
                    or ""
                ).strip()
                cr = str(row.get("cr") or "").strip()
                desc_cr = str(row.get("desc_cr") or "").strip()

                if not recebedor:
                    raise ValueError(
                        f"NF {row.numero_nf} sem Recebedor. "
                        "Preencha a tratativa antes de gerar os arquivos."
                    )

                final_pdf_bytes = item["bytes"]
                try:
                    final_pdf_bytes = apply_operational_stamp(
                        final_pdf_bytes,
                        data_chegada=data_chegada,
                        cr=cr,
                        desc_cr=desc_cr,
                        natureza=nature,
                        recebido_por=recebedor,
                    )
                    stamp_applied = True
                except Exception as exc:
                    raise ValueError(
                        f"Falha ao aplicar o controle interno na NF "
                        f"{row.numero_nf}: {exc}"
                    ) from exc

                archive.writestr(
                    archive_path,
                    final_pdf_bytes,
                )

                manifest.append(
                    {
                        "lote_id": batch,
                        "arquivo_original": str(row.arquivo_original),
                        "arquivo_final": final_name,
                        "tipo_documento": "NF-e",
                        "numero_nf": normalized_nf(row.numero_nf),
                        "serie": str(row.serie),
                        "chave_nfe": str(row.chave_nfe),
                        "cnpj_fornecedor": str(row.cnpj_fornecedor),
                        "fornecedor_padrao": str(row.fornecedor_padrao),
                        "vencimento": parsed_due.isoformat(),
                        "natureza": nature,
                        "prioridade_mrp": bool(
                            row.get("prioridade_mrp")
                        ),
                        "pre_nota_status": str(
                            row.get("pre_nota_status") or ""
                        ),
                        "pre_nota_em": (
                            str(row.get("pre_nota_em") or "") or None
                        ),
                        "metodo_fornecedor": str(
                            row.metodo_fornecedor
                        ),
                        "confianca": int(row.confianca),
                        "status": "REALIZADO",
                        "operador": None,
                        "recebido_em": processed_at,
                        "pdf_criado_em": processed_at,
                        "processado_em": processed_at,
                        "cr": cr or None,
                        "desc_cr": desc_cr or None,
                        "recebedor": recebedor or None,
                        "origem_dados": (
                            str(row.get("origem_dados") or "").strip()
                            or None
                        ),
                        "data_chegada": (
                            data_chegada.isoformat()
                            if data_chegada
                            else None
                        ),
                        "carimbo_aplicado": stamp_applied,
                        "empresa_sigla": str(
                            row.get("empresa_sigla") or ""
                        ).upper().strip() or None,
                    }
                )

        zip_name = (
            f"NF´s - {date_label} - {package} - {company}.zip"
        )
        outputs[zip_name] = buffer.getvalue()

    # CT-e: um único ZIP por empresa, independentemente de MP/UC/prioridade.
    file_company = {
        str(row.get("file_id") or ""): str(
            row.get("empresa_sigla") or ""
        ).upper().strip()
        for _, row in work.iterrows()
        if str(row.get("file_id") or "").strip()
    }
    key_companies: dict[str, set[str]] = {}
    number_companies: dict[str, set[str]] = {}
    for _, nf_row in work.iterrows():
        company = str(nf_row.get("empresa_sigla") or "").upper().strip()
        key = digits_only(nf_row.get("chave_nfe"))
        number = normalized_nf(nf_row.get("numero_nf"))
        if company not in {"SEN", "SEE", "STA"}:
            continue
        if len(key) == 44 and key[20:22] == "55":
            key_companies.setdefault(key, set()).add(company)
        if number:
            number_companies.setdefault(number, set()).add(company)

    ctes_by_company: dict[str, list[dict]] = {
        "SEN": [],
        "SEE": [],
        "STA": [],
    }

    for cte in st.session_state.get("cte_links") or []:
        linked_ids = {
            str(value)
            for value in (cte.get("linked_file_ids") or [])
            if str(value).strip()
        }
        companies = {
            file_company.get(file_id, "")
            for file_id in linked_ids
        }
        companies = {
            company
            for company in companies
            if company in {"SEN", "SEE", "STA"}
        }
        if not companies:
            # IDs internos podem mudar em reprocessamentos; a chave fiscal
            # (44 dígitos, modelo 55) é a referência estável primária.
            for key in (cte.get("refs_nfe") or []):
                companies.update(key_companies.get(digits_only(key), set()))
        if not companies:
            # Número da NF só pode suprir a chave quando resolve a uma única
            # empresa neste lote. Nunca misturar notas homônimas entre filiais.
            for number in (cte.get("linked_nf_numbers") or []):
                options = number_companies.get(normalized_nf(number), set())
                if len(options) == 1:
                    companies.update(options)
        if not companies:
            raise ValueError(
                f"CT-e {cte.get('numero_cte') or 'SEM NÚMERO'} possui DACTE "
                "vinculado, mas sua NF-e não foi localizada com segurança "
                "no lote atual. Revise a chave fiscal na etapa 2."
            )

        if len(companies) != 1:
            raise ValueError(
                f"LOTE BLOQUEADO: CT-e {cte.get('numero_cte') or ''} "
                "foi associado a empresas distintas ou ambíguas."
            )
        for company in companies:
            ctes_by_company[company].append(cte)

    # Resolve fornecedores através das NFs deste lote. O CT-e pode ter sido
    # preparado antes da atualização e ainda não guardar esse dado.
    cte_source_rows = work.to_dict("records")
    cte_manifested = set()
    for company, ctes in ctes_by_company.items():
        if not ctes:
            continue

        buffer = io.BytesIO()
        used = set()
        with zipfile.ZipFile(
            buffer,
            "w",
            compression=zipfile.ZIP_DEFLATED,
        ) as archive:
            for cte in ctes:
                # A geração antiga permitia arquivos com nomes de 240 bytes,
                # inviáveis ao extrair ZIP dentro de pastas do Windows.
                original_name = str(
                    cte.get("arquivo_final") or cte.get("arquivo_original") or ""
                ).strip()
                supplier_name = (
                    cte_supplier_from_rows(cte, cte_source_rows)
                    or str(cte.get("fornecedor_vinculado") or "").strip()
                )
                if not supplier_name:
                    raise ValueError(
                        f"CT-e {cte.get('numero_cte') or ''} sem fornecedor "
                        "confirmado nas NF-es vinculadas. Confira a etapa 2."
                    )
                all_referenced_numbers = [
                    normalized_nf(digits_only(ref)[25:34])
                    for ref in cte.get("refs_nfe") or []
                    if len(digits_only(ref)) == 44 and digits_only(ref)[20:22] == "55"
                ] or list(cte.get("linked_nf_numbers") or [])
                cte_name = (
                    cte_zip_safe_name(
                        original_name,
                        str(cte.get("numero_cte") or ""),
                        str(cte.get("transportadora") or ""),
                        all_referenced_numbers,
                        str(cte.get("chave_cte") or ""),
                        supplier_name,
                    )
                    if original_name else ""
                )
                cte_bytes = cte.get("bytes")

                if not cte_name or not cte_bytes:
                    raise ValueError(
                        f"CT-e {cte.get('numero_cte') or ''} "
                        "vinculado sem arquivo disponível."
                    )

                if cte_name.casefold() in used:
                    raise ValueError(
                        f"Nome de CT-e duplicado no pacote {company}: {cte_name}. "
                        "A geração foi interrompida para não perder documento."
                    )
                used.add(cte_name.casefold())
                archive.writestr(cte_name, cte_bytes)

                cte_key = (
                    str(cte.get("chave_cte") or "").strip()
                    or str(cte.get("cte_id") or "").strip()
                    or cte_name
                )
                if cte_key not in cte_manifested:
                    cte_manifested.add(cte_key)
                    manifest.append(
                        {
                            "lote_id": batch,
                            "arquivo_original": str(
                                cte.get("arquivo_original") or ""
                            ),
                            "arquivo_final": cte_name,
                            "tipo_documento": "CT-e",
                            "numero_cte": str(
                                cte.get("numero_cte") or ""
                            ),
                            "chave_cte": str(
                                cte.get("chave_cte") or ""
                            ),
                            "nfs_vinculadas": ", ".join(all_referenced_numbers),
                            "transportadora": str(
                                cte.get("transportadora") or ""
                            ),
                            "cnpj_transportadora": str(
                                cte.get("cnpj_transportadora") or ""
                            ),
                            "tomador_servico": str(
                                cte.get("tomador_servico") or ""
                            ),
                            "cnpj_tomador": str(
                                cte.get("cnpj_tomador") or ""
                            ),
                            "empresa_sigla": company,
                            "status": "REALIZADO",
                            "operador": None,
                            "recebido_em": processed_at,
                            "pdf_criado_em": processed_at,
                            "processado_em": processed_at,
                            "origem_dados": str(
                                cte.get("origem") or "CT-e"
                            ),
                            "carimbo_aplicado": False,
                            "prioridade_mrp": False,
                        }
                    )

        zip_name = f"CTE´s - {date_label} - {company}.zip"
        outputs[zip_name] = buffer.getvalue()

    # Remessas sem pré-nota são anexos fiscais comprovados por XML.
    # Nunca ganham vencimento, cobrança ou carimbo de material recebido.
    if validated_auxiliary:
        aux_companies = {}
        for cte in st.session_state.get("cte_links") or []:
            keys = {digits_only(ref) for ref in cte.get("refs_nfe") or []}
            for company, company_ctes in ctes_by_company.items():
                if cte not in company_ctes:
                    continue
                for key in keys & set(validated_auxiliary):
                    aux_companies.setdefault(key, set()).add(company)
        for key in validated_auxiliary:
            if len(aux_companies.get(key, set())) != 1:
                raise ValueError(
                    "LOTE BLOQUEADO: remessa auxiliar sem destino SETTA "
                    "unívoco entre os CT-es selecionados."
                )
        for company in ("SEN", "SEE", "STA"):
            group_keys = [
                key for key in sorted(validated_auxiliary)
                if company in aux_companies.get(key, set())
            ]
            if not group_keys:
                continue
            buffer = io.BytesIO()
            used_remessa_names = set()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                for key in group_keys:
                    aux = validated_auxiliary[key]
                    safe_name = str(aux["arquivo_final"] or "").strip()
                    if not safe_name or safe_name.casefold() in used_remessa_names:
                        raise ValueError(
                            "LOTE BLOQUEADO: remessas com nomes duplicados "
                            "ou inválidos. Confira os XMLs antes de gerar o ZIP."
                        )
                    used_remessa_names.add(safe_name.casefold())
                    archive.writestr(safe_name, aux["bytes"])
                    manifest.append({
                        "lote_id": batch,
                        "arquivo_original": "BIBLIOTECA XML - REMESSA SEM PRE-NOTA",
                        "arquivo_final": aux["arquivo_final"],
                        "tipo_documento": "NF-e",
                        "chave_nfe": key,
                        "numero_nf": aux["numero"],
                        "cnpj_fornecedor": aux["cnpj"],
                        "fornecedor_padrao": aux["fornecedor"],
                        "natureza": "SIMPLES REMESSA",
                        "origem_dados": "REMESSA_AUXILIAR_SEM_PRE_NOTA",
                        "status": "REALIZADO",
                        "operador": None,
                        "recebido_em": processed_at,
                        "pdf_criado_em": processed_at,
                        "processado_em": processed_at,
                        "carimbo_aplicado": False,
                        "empresa_sigla": company,
                        "prioridade_mrp": False,
                    })
            outputs[f"REMESSAS SEM PRE-NOTA - {date_label} - {company}.zip"] = buffer.getvalue()

    nf_manifest_count = sum(
        1
        for item in manifest
        if not is_cte_document_type(item.get("tipo_documento"))
        and item.get("origem_dados") != "REMESSA_AUXILIAR_SEM_PRE_NOTA"
    )
    cte_manifest_count = sum(
        1
        for item in manifest
        if is_cte_document_type(item.get("tipo_documento"))
    )

    # Todos os CT-es ativos devem aparecer no manifesto. Os identificadores
    # locais não são estáveis após reanálise e não definem a elegibilidade.
    expected_cte_keys = set()
    for cte in st.session_state.get("cte_links") or []:
        cte_key = (
            str(cte.get("chave_cte") or "").strip()
            or str(cte.get("cte_id") or "").strip()
            or str(cte.get("arquivo_final") or cte.get("arquivo_original") or "").strip()
        )
        if cte_key:
            expected_cte_keys.add(cte_key)

    expected_nf_count = len(work)
    expected_cte_count = len(expected_cte_keys)

    if nf_manifest_count != expected_nf_count:
        raise ValueError(
            f"Conferência de geração falhou: {expected_nf_count} NF(s) selecionada(s), "
            f"mas {nf_manifest_count} registrada(s) na saída."
        )
    if cte_manifest_count != expected_cte_count:
        raise ValueError(
            f"Conferência de geração falhou: {expected_cte_count} CT-e(s) vinculado(s), "
            f"mas {cte_manifest_count} registrado(s) na saída."
        )

    # Verificação física de PDFs nos ZIPs. Quantidades iguais podem esconder
    # substituições ou documentos extras, por isso comparamos nomes e tipos.
    validate_zip_manifest(outputs, manifest)
    _link_stats = st.session_state.get("document_link_stats") or {}
    st.session_state.last_generation_audit = {
        "cte_localizados_biblioteca": cte_status["expected"],
        "cte_excluidos_tomador": cte_status["excluded"],
        "nf_recebidas": int(_link_stats.get("nf_classificados") or expected_nf_count),
        "nf_vinculadas": expected_nf_count,
        "nf_geradas": nf_manifest_count,
        "nf_remessas_auxiliares": len(validated_auxiliary),
        "cte_recebidos": int(_link_stats.get("cte_classificados") or expected_cte_count),
        "cte_vinculados": expected_cte_count,
        "cte_gerados": cte_manifest_count,
        "nf_erros_vinculo": int(_link_stats.get("erros_nf_vinculados") or 0),
        "cte_erros_vinculo": int(_link_stats.get("erros_cte_vinculados") or 0),
        "cte_desconsiderados_tomador": int(
            _link_stats.get("cte_desconsiderados_tomador") or 0
        ),
        "ignorados": int(_link_stats.get("ignorados") or 0),
        "lote_id": batch,
        "batch_signature": _current_nf_zip_signature(
            marked_snapshot.to_dict("records"),
            marked_work.to_dict("records"),
            list(st.session_state.get("cte_links") or []),
        ),
    }

    return outputs, manifest


def save_config_or_session(new_cfg: dict) -> tuple[bool, str]:
    new_cfg = dict(new_cfg)
    new_cfg.pop("naturezas", None)
    st.session_state.cfg = new_cfg
    if not db.configured():
        return False, "Configuração aplicada somente nesta sessão: SUPABASE_ANON_KEY ainda não está configurada neste app."
    db.save_config(new_cfg)
    st.session_state.db_synced = True
    return True, "Configuração salva no Supabase."


def enrich_cte_records_with_nf_data(frame: pd.DataFrame) -> pd.DataFrame:
    """Preenche a linha do CT-e com os dados operacionais da NF relacionada."""
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return frame

    out = frame.copy()
    if "tipo_documento" not in out.columns:
        return out

    is_cte = (
        out["tipo_documento"]
        .fillna("NF-e")
        .map(is_cte_document_type)
    )
    nf_rows = out[~is_cte].copy()
    cte_indexes = out.index[is_cte].tolist()

    if nf_rows.empty or not cte_indexes:
        return out

    nf_number_series = (
        nf_rows.get("numero_nf", pd.Series("", index=nf_rows.index))
        .fillna("")
        .astype(str)
        .map(normalized_nf)
    )

    inherit_cols = [
        "pre_nota_em",
        "cnpj_fornecedor",
        "fornecedor_padrao",
        "natureza",
        "vencimento",
        "pre_nota_status",
        "metodo_fornecedor",
        "confianca",
        "empresa_sigla",
        "recebedor",
        "cr",
        "desc_cr",
        "data_chegada",
    ]

    for idx in cte_indexes:
        refs = [
            normalized_nf(value)
            for value in re.split(
                r"[,;|]+",
                str(out.at[idx, "nfs_vinculadas"] if "nfs_vinculadas" in out.columns else ""),
            )
            if normalized_nf(value)
        ]
        if not refs:
            continue

        candidates = nf_rows[nf_number_series.isin(refs)].copy()
        if candidates.empty:
            continue

        if "lote_id" in out.columns and "lote_id" in candidates.columns:
            lote = str(out.at[idx, "lote_id"] or "").strip()
            same_lote = candidates[
                candidates["lote_id"].fillna("").astype(str).eq(lote)
            ]
            if not same_lote.empty:
                candidates = same_lote

        ref = candidates.iloc[0]
        out.at[idx, "numero_nf"] = ", ".join(dict.fromkeys(refs))

        for col in inherit_cols:
            if col in out.columns and col in ref.index:
                out.at[idx, col] = ref.get(col)

        if "prioridade_mrp" in out.columns:
            out.at[idx, "prioridade_mrp"] = bool(
                candidates.get(
                    "prioridade_mrp",
                    pd.Series(False, index=candidates.index),
                )
                .fillna(False)
                .astype(bool)
                .any()
            )

    return out


def current_process_records_for_tests() -> pd.DataFrame:
    """Retorna somente processamentos que concluíram o fluxo operacional."""
    if not SAVE_NF_HISTORY:
        frame = pd.DataFrame(
            st.session_state.get("current_test_manifest") or []
        )
        return enrich_cte_records_with_nf_data(frame)

    if db.configured():
        try:
            frame = pd.DataFrame(_cached_db_process_records())
        except Exception:
            frame = pd.DataFrame(st.session_state.history)
    else:
        frame = pd.DataFrame(st.session_state.history)

    if frame.empty or "status" not in frame.columns:
        return frame

    completed = {
        "REALIZADO",
        "ENVIADO",
        "PDF CRIADO",
    }
    frame = frame[
        frame["status"]
        .fillna("")
        .astype(str)
        .str.upper()
        .isin(completed)
    ].copy()
    return enrich_cte_records_with_nf_data(frame)


@st.cache_data(show_spinner=False, ttl=15, max_entries=1)
def _cached_nf_segunda_conferencia() -> dict:
    """A consulta é read-only; as telas reaproveitam uma fotografia curta."""
    return db.rpc("nf_email_previa_segunda_conferencia", {}, timeout=12) or {}


def _nf_segunda_conferencia_visual() -> dict:
    if not SAVE_NF_HISTORY or not db.configured():
        return {}
    try:
        return _cached_nf_segunda_conferencia()
    except Exception:
        # Não transformar falha de consulta em autorização para cobrança manual.
        return {}


def launch_tracking_frame(records: pd.DataFrame | None = None) -> pd.DataFrame:
    """Acompanha NF-e de matéria-prima no prazo de 24h excluindo finais de semana."""
    if not isinstance(records, pd.DataFrame):
        records = current_process_records_for_tests()
    if not isinstance(records, pd.DataFrame) or records.empty:
        return pd.DataFrame()

    frame = records.copy()
    _eligible = frame.apply(
        lambda r: acompanha_lancamento(
            r.get("tipo_documento", "NF-e"), r.get("natureza", "")
        ), axis=1,
    )
    frame = frame[_eligible].copy()
    if frame.empty or "enviado_em" not in frame.columns:
        return pd.DataFrame()

    frame["_sent"] = pd.to_datetime(
        frame["enviado_em"],
        errors="coerce",
        utc=True,
    ).dt.tz_convert(TZ)
    frame = frame[frame["_sent"].notna()].copy()
    if frame.empty:
        return pd.DataFrame()

    frame["_launched"] = pd.to_datetime(
        frame.get(
            "lancado_em",
            pd.Series(pd.NaT, index=frame.index),
        ),
        errors="coerce",
        utc=True,
    ).dt.tz_convert(TZ)
    frame["_checked"] = pd.to_datetime(
        frame.get(
            "lancamento_verificado_em",
            pd.Series(pd.NaT, index=frame.index),
        ),
        errors="coerce",
        utc=True,
    ).dt.tz_convert(TZ)
    frame["_start"] = pd.to_datetime(
        frame["_sent"].map(lambda dt: inicio_valido_envio(dt.to_pydatetime())),
        errors="coerce", utc=True,
    ).dt.tz_convert(TZ)
    frame["_deadline"] = pd.to_datetime(
        frame["_sent"].map(lambda dt: prazo_lancamento(dt.to_pydatetime())),
        errors="coerce", utc=True,
    ).dt.tz_convert(TZ)
    frame["_review"] = frame.get(
        "lancamento_conferencia_pendente",
        pd.Series(False, index=frame.index),
    ).fillna(False).eq(True)
    current = pd.Timestamp(now_local())

    def status(row):
        if pd.notna(row["_launched"]):
            return "LANÇAMENTO CONFIRMADO"
        if row["_review"]:
            return "CONFERIR FORNECEDOR"
        if (
            pd.notna(row["_checked"])
            and row["_checked"] > row["_deadline"]
        ):
            return "ATRASADO - COBRAR LANÇAMENTO"
        if current > row["_deadline"]:
            return "AGUARDANDO NOVO RELATÓRIO"
        if pd.notna(row["_checked"]):
            return "AGUARDANDO LANÇAMENTO"
        return "DENTRO DO PRAZO"

    frame["situacao_lancamento"] = frame.apply(status, axis=1)
    frame["dias_atraso_lancamento"] = frame.apply(
        lambda r: dias_atraso_uteis(r["_deadline"].to_pydatetime(), current.to_pydatetime())
        if pd.notna(r["_deadline"]) and r["situacao_lancamento"] in (
            "ATRASADO - COBRAR LANÇAMENTO", "AGUARDANDO NOVO RELATÓRIO",
        ) else 0,
        axis=1,
    )
    frame["prazo_lancamento"] = frame["_deadline"].dt.tz_localize(None)
    frame["inicio_prazo_lancamento"] = frame["_start"].dt.tz_localize(None)
    frame["enviado_em_local"] = frame["_sent"].dt.tz_localize(None)
    frame["lancado_em_local"] = frame["_launched"].dt.tz_localize(None)
    frame["verificado_em_local"] = frame["_checked"].dt.tz_localize(None)
    order = {
        "ATRASADO - COBRAR LANÇAMENTO": 0,
        "CONFERIR FORNECEDOR": 1,
        "AGUARDANDO NOVO RELATÓRIO": 2,
        "AGUARDANDO LANÇAMENTO": 3,
        "DENTRO DO PRAZO": 4,
        "LANÇAMENTO CONFIRMADO": 5,
    }
    frame["_ord_lanc"] = (
        frame["situacao_lancamento"].map(order).fillna(9)
    )
    return frame.sort_values(
        ["_ord_lanc", "prazo_lancamento"],
        ascending=[True, True],
        na_position="last",
    ).drop(columns="_ord_lanc")


def render_launch_tracking_panel(
    records: pd.DataFrame | None = None,
    title: str = "",
) -> None:
    frame = launch_tracking_frame(records)
    frame = aplicar_segunda_conferencia(
        frame, "situacao_lancamento", _nf_segunda_conferencia_visual(),
    )
    if title:
        st.markdown(f"#### {title.upper()}")
    if frame.empty:
        st.caption("SEM NFs ENVIADAS EM ACOMPANHAMENTO.")
        return

    overdue = frame[
        frame["situacao_lancamento"].eq(
            "ATRASADO - COBRAR LANÇAMENTO"
        )
    ]
    # As pendências vencidas ficam nos indicadores e no relatório consolidado.
    supplier_review = frame[
        frame["situacao_lancamento"].eq("CONFERIR FORNECEDOR")
    ]
    if not supplier_review.empty:
        st.warning(
            f"{len(supplier_review)} NF(s) exigem conferência do fornecedor "
            "antes de confirmar o lançamento; similaridade de nome não basta."
        )

    cols = [
        col for col in [
            "numero_nf",
            "fornecedor_padrao",
            "enviado_em_local",
            "inicio_prazo_lancamento",
            "prazo_lancamento",
            "dias_atraso_lancamento",
            "verificado_em_local",
            "lancado_em_local",
            "situacao_lancamento",
        ]
        if col in frame.columns
    ]
    _setta_dataframe(
        frame[cols],
        use_container_width=True,
        hide_index=True,
        column_config={
            "numero_nf": "NF",
            "fornecedor_padrao": st.column_config.TextColumn(
                "FORNECEDOR",
                width="large",
            ),
            "enviado_em_local": st.column_config.DatetimeColumn(
                "ENVIADO EM",
                format="DD/MM/YYYY HH:mm",
            ),
            "inicio_prazo_lancamento": st.column_config.DatetimeColumn(
                "INÍCIO CONSIDERADO",
                format="DD/MM/YYYY HH:mm",
            ),
            "prazo_lancamento": st.column_config.DatetimeColumn(
                "PRAZO 24H · SEM FINS DE SEMANA",
                format="DD/MM/YYYY HH:mm",
            ),
            "dias_atraso_lancamento": st.column_config.NumberColumn(
                "DIAS DE ATRASO · SEM FINS DE SEMANA", format="%d",
                help="Dias equivalentes de 24h após o prazo, ignorando sábados e domingos; fração conta como um dia.",
            ),
            "verificado_em_local": st.column_config.DatetimeColumn(
                "ÚLTIMO RELATÓRIO VERIFICADO",
                format="DD/MM/YYYY HH:mm",
            ),
            "lancado_em_local": st.column_config.DatetimeColumn(
                "LANÇAMENTO CONFIRMADO EM",
                format="DD/MM/YYYY HH:mm",
            ),
            "situacao_lancamento": st.column_config.TextColumn(
                "SITUAÇÃO",
                width="medium",
            ),
        },
    )


def render_accounting_email_preview() -> None:
    """Prévia contábil e disparo manual de teste com PIN de autorização."""
    st.markdown('<div class="topic-divider"></div>', unsafe_allow_html=True)
    section_band(
        "NOTIFICAÇÕES · CONTABILIDADE",
        "PRÉVIA DE COBRANÇA DE NFs VENCIDAS",
        "ACOMPANHAMENTO · ENVIO AUTOMÁTICO E HOMOLOGAÇÃO",
    )
    st.caption(
        "Esta prévia considera NF-e de COMPRA DE MATERIA PRIMA ou "
        "EPI GERA ESTOQUE com 24h vencidas e ausência de lançamento "
        "verificada no STSUP01 e na segunda conferência do MES (Nota lançada). "
        "A fotografia integral do MES deve ter sido extraída nos últimos 90 minutos. "
        "O MES não confirma a escrituração fiscal do Protheus."
    )
    st.info(
        "PRODUÇÃO CONTROLADA PELO AGENDADOR DO SUPABASE. "
        "O envio automático ocorre em dias úteis, entre 07h e 18h "
        "(horário de Brasília), com limite de até 2 mensagens por dia. "
        "Somente versões novas e válidas do STSUP01 e NFs efetivamente "
        "vencidas podem gerar cobranças, após a conferência atual do MES. "
        "Sem pendências, com STSUP01 defasado ou sem cobertura integral recente, não há disparo. "
        "A homologação abaixo permanece isolada dos destinatários de produção."
    )
    st.markdown("#### HOMOLOGAÇÃO DE E-MAIL · DADOS FICTÍCIOS")
    from nf_email_notifications import gerar_previa_visual_ficticia

    st.download_button(
        "BAIXAR PRÉVIA VISUAL DO E-MAIL · HTML (SEM ENVIO)",
        data=gerar_previa_visual_ficticia(now_local()).encode("utf-8"),
        file_name="setta_modelo_email_homologacao.html",
        mime="text/html",
        use_container_width=True,
        help="Abre o modelo com duas notas fictícias. Não utiliza a API e não envia e-mails.",
    )
    st.caption(
        "Escolha entre o teste técnico já validado e uma prévia realista "
        "com o MESMO assunto-base, texto e tabela previstos para a cobrança. "
        "A prévia inclui apenas identificação de HOMOLOGAÇÃO, nunca NFs reais. "
        "Destinatários de homologação definidos na configuração privada; "
        "a lista de produção é controlada separadamente no banco."
    )
    if not acesso_teste_configurado():
        st.info(
            "Simulação indisponível: configure NFS_EMAIL_API_TOKEN e "
            "NFS_EMAIL_OPERATOR_PIN nos segredos do Streamlit."
        )
    else:
        with st.form("nf_email_simulacao", enter_to_submit=False):
            _modelo_email = st.radio(
                "MODELO DO E-MAIL",
                (
                    "PRÉVIA REALISTA · MODELO DA COBRANÇA",
                    "SIMULAÇÃO TÉCNICA · TESTE DE INTEGRAÇÃO",
                ),
                horizontal=True, key="nf_email_modelo",
            )
            _pin_sim = st.text_input(
                "PIN DO OPERADOR · SIMULAÇÃO", type="password",
                max_chars=256, key="nf_sim_pin",
            )
            _confirm_sim = st.checkbox(
                "Autorizo UM envio real com dados fictícios aos destinatários "
                "configurados no Power Automate.",
                key="nf_sim_confirm",
            )
            # Nunca desabilitar submit com base em checkbox que está
            # dentro do mesmo form: o valor só chega ao backend no submit.
            _send_sim = st.form_submit_button(
                "ENVIAR PRÉVIA REALISTA PARA HOMOLOGAÇÃO"
                if _modelo_email.startswith("PRÉVIA REALISTA")
                else "ENVIAR SIMULAÇÃO PARA HOMOLOGAÇÃO",
                type="primary", use_container_width=True,
            )
        if _send_sim and not _confirm_sim:
            st.warning("Marque a autorização antes de solicitar o envio.")
        elif _send_sim and not str(_pin_sim or "").strip():
            st.warning("Informe o PIN do operador antes de solicitar o envio.")
        elif _send_sim:
            try:
                # Carregamento somente no clique: evita indisponibilidade de todo o
                # Streamlit durante propagação de uma nova versão do módulo auxiliar.
                import importlib
                import nf_email_delivery

                _email_module = importlib.reload(nf_email_delivery)
                _method = (
                    "enviar_previa_realista_contabilidade"
                    if _modelo_email.startswith("PRÉVIA REALISTA")
                    else "enviar_simulacao_contabilidade"
                )
                _sender = getattr(_email_module, _method, None)
                if not callable(_sender):
                    raise RuntimeError(
                        "Módulo de homologação desatualizado. Reinicie o aplicativo "
                        "pelo painel do Streamlit Cloud e tente novamente."
                    )
                _result_sim = _sender(_pin_sim)
                _status_sim = str(_result_sim.get("status") or "")
                if _status_sim == "ACEITO":
                    st.success(
                        "O fluxo aceitou a simulação. Verifique o histórico "
                        "do Power Automate e o recebimento pelos destinatários configurados."
                    )
                else:
                    _webhook_messages = {
                        "LIMITE_DIARIO": (
                            "Limite de homologação atingido: até 4 testes por dia "
                            "(horário de Brasília). Nenhum e-mail foi enviado nesta "
                            "tentativa. O limite é renovado automaticamente à "
                            "meia-noite. Para avaliar o layout agora, utilize "
                            "'BAIXAR PRÉVIA VISUAL DO E-MAIL · HTML (SEM ENVIO)'."
                        ),
                        "WEBHOOK_SEGREDO_AUSENTE": (
                            "O segredo NFS_EMAIL_WORKFLOW_URL está ausente ou vazio "
                            "no Supabase → Edge Functions → Secrets."
                        ),
                        "WEBHOOK_URL_INVALIDA": (
                            "O segredo NFS_EMAIL_WORKFLOW_URL não contém uma URL "
                            "HTTPS válida. Copie o campo URL HTTP do primeiro bloco."
                        ),
                        "WEBHOOK_DOMINIO_NAO_PERMITIDO": (
                            "O endereço cadastrado não é um domínio permitido "
                            "do Power Automate. Verifique a origem da URL."
                        ),
                        "WEBHOOK_NAO_E_URL_HTTP_DO_GATILHO": (
                            "Foi cadastrado um link diferente da URL HTTP do gatilho "
                            "do Power Automate. Não use o endereço da barra do navegador."
                        ),
                        "WEBHOOK_URL_SEM_ASSINATURA": (
                            "A URL do gatilho está incompleta, sem assinatura. "
                            "Copie-a pelo ícone ao lado de URL HTTP."
                        ),
                        "WEBHOOK_NAO_CONFIGURADO": (
                            "O webhook não foi reconhecido pelo Supabase."
                        ),
                    }
                    st.warning(
                        "Simulação não enviada: " +
                        _webhook_messages.get(
                            _status_sim, _status_sim.replace("_", " ")
                        )
                    )
            except Exception as exc:
                st.error("Simulação não confirmada: " + str(exc))

    try:
        segunda = db.rpc("nf_email_previa_segunda_conferencia", {}, timeout=20) or {}
        mes_lancadas = sum(
            row.get("status") == "NOTA_LANCADA_MES"
            for row in segunda.get("resultados") or []
        )
        st.caption(
            f"MES: {central_data.format_dt(segunda.get('extraido_em'))} · "
            f"{segunda.get('total_origem') or 0} registros · "
            f"{mes_lancadas} nota(s) identificada(s) como lançadas no MES, fora da cobrança."
        )
        st.caption(
            "STSUP01 · corte real de digitação: "
            + str(segunda.get("corte_stsup01") or "não aferido nesta versão")
            + " · " + str(segunda.get("status_stsup01") or "").replace("_", " ")
        )
        if segunda.get("status") != "OK":
            st.warning(
                "COBRANÇA BLOQUEADA · CONFERÊNCIA DAS FONTES: "
                + str(segunda.get("status") or "INDETERMINADA").replace("_", " ")
            )
            return
        tracking = launch_tracking_frame()
        elegiveis = set(str(v) for v in segunda.get("elegiveis_ids") or [])
        if not tracking.empty and "id" in tracking.columns:
            tracking = tracking[tracking["id"].astype(str).isin(elegiveis)].copy()
        elif not tracking.empty:
            raise RuntimeError("Prévia sem identidade persistida; não é possível cruzar com o MES.")
        pendencias = preparar_cobrancas(tracking)
    except Exception as exc:
        st.error("Não foi possível preparar a prévia: " + str(exc))
        return

    st.metric("NFs ELEGÍVEIS PARA COBRANÇA", len(pendencias))
    if pendencias.empty:
        st.success("Nenhuma NF elegível após a segunda conferência do MES.")
        return

    _setta_dataframe(pendencias, use_container_width=True, hide_index=True)
    data_ref = now_local()
    try:
        html = montar_email_html(pendencias, data_ref)
        assunto = assunto_cobranca(data_ref)
    except Exception as exc:
        st.error("Falha ao montar a mensagem: " + str(exc))
        return
    st.text_input("ASSUNTO DO E-MAIL", value=assunto, disabled=True)
    st.download_button(
        "BAIXAR PRÉVIA DO E-MAIL · HTML",
        data=html.encode("utf-8"), file_name="previsao_cobranca_nfs.html",
        mime="text/html", use_container_width=True,
    )
    st.caption(
        "A prévia permite conferir o conteúdo independentemente do "
        "agendamento automático de produção."
    )

    st.markdown("#### DISPARO DE HOMOLOGAÇÃO")
    st.caption(
        "O servidor utilizará somente os dois destinatários de TESTE "
        "configurados no banco Supabase. Não é possível alterá-los "
        "na página. Nenhuma mensagem será enviada aos destinatários definitivos."
    )
    if not acesso_teste_configurado():
        st.info(
            "Disparo indisponível até configurar NFS_EMAIL_API_TOKEN e "
            "NFS_EMAIL_OPERATOR_PIN nos segredos do Streamlit, além do "
            "fluxo do Microsoft 365 e dos dois destinatários de teste no Supabase."
        )
    else:
        with st.form("nf_email_teste", enter_to_submit=False):
            _pin = st.text_input(
                "PIN DO OPERADOR AUTORIZADO", type="password",
                max_chars=256,
            )
            _confirm = st.checkbox(
                "Confirmo o envio de uma mensagem de TESTE "
                "somente aos dois destinatários de homologação."
            )
            _send = st.form_submit_button(
                "ENVIAR E-MAIL DE TESTE",
                type="primary", use_container_width=True,
                disabled=not _confirm,
            )
        if _send:
            try:
                _response = enviar_teste_contabilidade(_pin)
                _test_status = str(_response.get("status") or "")
                if _test_status == "ACEITO":
                    st.success(
                        "O fluxo do Microsoft 365 aceitou a notificação "
                        "de teste. Confirme o recebimento na caixa de e-mail."
                    )
                else:
                    st.warning(
                        "Teste não enviado: " + _test_status.replace("_", " ")
                    )
            except Exception as exc:
                st.error("Teste não confirmado: " + str(exc))



def persist_pre_notes_current(source_name: str = "app") -> dict:
    frame = st.session_state.pre_notes
    if not SAVE_NF_HISTORY or not db.configured():
        return {"registros": len(frame) if isinstance(frame, pd.DataFrame) else 0}

    rows = []
    if isinstance(frame, pd.DataFrame) and not frame.empty:
        for _, row in frame.iterrows():
            data_pre = normalized_business_date(row.get("data_pre_nota"))
            rows.append({
                "numero_nf": normalized_nf(row.get("numero_nf")),
                "cnpj": digits_only(row.get("cnpj")),
                "fornecedor": str(row.get("fornecedor") or "").strip(),
                "recebedor": str(row.get("recebedor") or "").strip(),
                "status": str(row.get("status") or "").strip(),
                "data_pre_nota": data_pre.isoformat() if data_pre else None,
                "natureza": str(row.get("natureza") or "").strip(),
            })
    result = db.replace_pre_notes(rows, source_name)
    _invalidate_pre_notes_cache()
    return result


def persist_mrp_current() -> dict:
    detail = st.session_state.get("mrp_impact_detail")
    summary = st.session_state.get("mrp_priority_summary")
    if not SAVE_NF_HISTORY or not db.configured():
        return {
            "detalhe": len(detail) if isinstance(detail, pd.DataFrame) else 0,
            "resumo": len(summary) if isinstance(summary, pd.DataFrame) else 0,
        }

    result = db.save_mrp_load(
        dataframe_records_for_db(detail if isinstance(detail, pd.DataFrame) else pd.DataFrame()),
        dataframe_records_for_db(summary if isinstance(summary, pd.DataFrame) else pd.DataFrame()),
        list(st.session_state.get("mrp_priority_files") or []),
        st.session_state.get("mrp_priority_stats") or {},
    )
    _invalidate_mrp_cache()
    return result


def flow_nf_key(row: pd.Series | dict) -> str:
    nf = normalized_nf(row.get("numero_nf"))
    supplier = str(
        row.get("fornecedor")
        or row.get("fornecedor_padrao")
        or row.get("fornecedor_validacao")
        or ""
    ).strip()
    supplier_norm = supplier_validation_name(supplier)
    if nf and supplier_norm:
        return f"{nf}|{supplier_norm}"
    return nf


def _active_excluded_nf_numbers() -> set[str]:
    return {
        normalized_nf(value)
        for value in (st.session_state.get("excluded_nf_numbers") or set())
        if normalized_nf(value)
    }


def _filter_excluded_nfs(frame: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame) or frame.empty or "numero_nf" not in frame.columns:
        return frame.copy() if isinstance(frame, pd.DataFrame) else pd.DataFrame()
    excluded = _active_excluded_nf_numbers()
    if not excluded:
        return frame.copy()
    mask = frame["numero_nf"].map(normalized_nf).isin(excluded)
    return frame.loc[~mask].copy().reset_index(drop=True)


def _register_excluded_nfs(
    numbers,
    reason: str,
    source: str,
) -> dict:
    normalized = sorted({
        normalized_nf(value)
        for value in (numbers or [])
        if normalized_nf(value)
    })
    if not normalized:
        return {"marcados": 0}

    result = {"marcados": len(normalized)}
    if db.configured():
        result = db.mark_documents_excluded(
            normalized,
            reason=reason,
            source=source,
            operator="",
        )
        _invalidate_excluded_cache()

    current = _active_excluded_nf_numbers()
    current.update(normalized)
    st.session_state.excluded_nf_numbers = current

    records = list(st.session_state.get("excluded_nf_records") or [])
    known = {
        normalized_nf(item.get("numero_nf")): item
        for item in records
        if normalized_nf(item.get("numero_nf"))
    }
    stamp = now_local().isoformat(timespec="seconds")
    for nf in normalized:
        known[nf] = {
            "numero_nf": nf,
            "ativo": True,
            "motivo": reason,
            "origem": source,
            "operador": "",
            "atualizado_em": stamp,
        }
    st.session_state.excluded_nf_records = list(known.values())
    return result


def _restore_excluded_nfs(numbers) -> dict:
    normalized = sorted({
        normalized_nf(value)
        for value in (numbers or [])
        if normalized_nf(value)
    })
    if not normalized:
        return {"restaurados": 0}

    result = {"restaurados": len(normalized)}
    if db.configured():
        result = db.restore_excluded_documents(normalized)
        _invalidate_excluded_cache()

    remove = set(normalized)
    st.session_state.excluded_nf_numbers = (
        _active_excluded_nf_numbers() - remove
    )
    st.session_state.excluded_nf_records = [
        item
        for item in (st.session_state.get("excluded_nf_records") or [])
        if normalized_nf(item.get("numero_nf")) not in remove
    ]
    return result


def _reconcile_excluded_after_launch(
    launch_report: pd.DataFrame,
    source_pre_notes: pd.DataFrame,
) -> dict:
    """Remove exclusão manual só após STSUP01 válido, identidade e TES completos."""
    active = _active_excluded_nf_numbers()
    if not active:
        return {"restaurados": 0}
    if not isinstance(launch_report, pd.DataFrame) or launch_report.empty:
        return {"restaurados": 0}

    # Filtrar primeiro pelas NFs excluídas; evita varrer os fornecedores
    # de toda a carga STSUP01 numa rotina com poucas exclusões ativas.
    report = launch_report[
        launch_report["numero_nf"].map(normalized_nf).isin(active)
    ].copy()
    if report.empty:
        return {"restaurados": 0}
    report["cnpj_resolvido"], _ = _supplier_cnpj_lookup(report)
    known_identities = {
        normalized_nf(row.get("numero_nf")): row.get("identidades") or []
        for row in (st.session_state.get("excluded_nf_records") or [])
        if normalized_nf(row.get("numero_nf"))
    }
    confirmed = excluded_nfs_with_confirmed_launch(
        active, source_pre_notes, report,
        identities_by_nf=known_identities,
        normalize_nf=normalized_nf,
        normalize_name=supplier_validation_name,
        supplier_similarity=supplier_similarity,
        normalize_supplier_code=_supplier_code_norm,
        digits_only=digits_only,
    )
    if not confirmed:
        return {"restaurados": 0}
    # O banco mantém motivo, origem e operador. Apenas marca ativo=false;
    # nenhuma pré-nota ou processamento real é apagado.
    result = _restore_excluded_nfs(confirmed)
    return {"restaurados": int(result.get("restaurados", 0)),
            "nfs_confirmadas": confirmed}


def render_excluded_nf_manager() -> None:
    records = list(st.session_state.get("excluded_nf_records") or [])
    if not records:
        return

    with st.expander(
        f"NFs DESCONSIDERADAS ({len(records)})",
        expanded=False,
    ):
        view = pd.DataFrame(records)
        visible = [
            col for col in [
                "numero_nf", "motivo", "origem", "atualizado_em"
            ]
            if col in view.columns
        ]
        if visible:
            _setta_dataframe(
                view[visible].fillna("NÃO INFORMADO"),
                use_container_width=True,
                hide_index=True,
                column_config={
                    "numero_nf": "NF",
                    "motivo": "MOTIVO",
                    "origem": "ORIGEM",
                    "atualizado_em": "ATUALIZADO EM",
                },
            )

        options = sorted(
            {
                normalized_nf(item.get("numero_nf"))
                for item in records
                if normalized_nf(item.get("numero_nf"))
            }
        )
        selected = st.multiselect(
            "NFs QUE DEVEM VOLTAR AO FLUXO",
            options,
            key="restore_excluded_nf_numbers",
        )
        if st.button(
            "REINCLUIR NFs SELECIONADAS",
            use_container_width=True,
            disabled=not selected,
            key="restore_excluded_nf_button",
        ):
            restored = _restore_excluded_nfs(selected)
            st.session_state["_force_central_nfs_sync"] = True
            set_flash(
                "_flash_nf",
                "success",
                f"{int(restored.get('restaurados', len(selected)))} NF(s) liberada(s) para retornar ao fluxo.",
            )
            st.rerun()


def _awaiting_send_records(records: pd.DataFrame | None = None) -> pd.DataFrame:
    if not isinstance(records, pd.DataFrame):
        records = current_process_records_for_tests()
    if not isinstance(records, pd.DataFrame) or records.empty:
        return pd.DataFrame()

    frame = records.copy()
    status_series = (
        frame.get("status", pd.Series("", index=frame.index))
        .fillna("")
        .astype(str)
        .str.upper()
    )
    sent_series = pd.to_datetime(
        frame.get("enviado_em", pd.Series(pd.NaT, index=frame.index)),
        errors="coerce",
    )
    return frame[
        status_series.isin({"REALIZADO", "PDF CRIADO"})
        & sent_series.isna()
    ].copy()


def _reset_nf_session_flow() -> None:
    st.session_state.analysis = pd.DataFrame()
    st.session_state.pdfs = {}
    st.session_state.zip_outputs = {}
    st.session_state.prefilter_rejected = []
    st.session_state.prefilter_resolved = []
    st.session_state.prefilter_files = {}
    st.session_state.prefilter_stats = {}
    st.session_state.cte_links = []
    st.session_state.cte_auxiliary_remessas = {}
    st.session_state.cte_rejected = []
    st.session_state.cte_outputs = {}
    st.session_state.cte_ignored_count = 0
    st.session_state.cte_ignored_non_setta = []
    st.session_state.document_ignored_items = []
    st.session_state.document_link_stats = {}
    st.session_state.document_upload_cache = []
    st.session_state.pop("nf_xml_auto_signature", None)
    st.session_state.pop("nf_xml_auto_stats", None)
    st.session_state.document_reprocess_needed = False
    st.session_state.nf_stage2_search_started = False
    st.session_state.last_generation_audit = {}
    st.session_state.nf_selected_flow_keys = set()
    st.session_state.nf_stage2_batch_keys = set()
    st.session_state.nf_stage2_batch_snapshot = pd.DataFrame()
    st.session_state.nf_stage1_selection = None
    st.session_state.nf_stage1_selection_draft = None
    st.session_state.nf_stage1_selection_saved = False
    st.session_state.nf_documents_analyzed_signature = ""
    st.session_state.nf_documents_current_signature = ""
    st.session_state["_nf_stage1_editor_rev"] = int(st.session_state.get("_nf_stage1_editor_rev") or 0) + 1
    st.session_state.pop("pending_fiscal_documents", None)
    st.session_state.pop("pending_pre_notes_editor", None)
    st.session_state.pop("linked_documents_to_delete", None)
    st.session_state.nf_flow_stage = 1
    st.session_state.pop("_nf_send_confirmation_batch", None)


def _set_nf_flow_stage(stage: int) -> None:
    target = max(1, min(3, int(stage)))
    st.session_state.nf_flow_stage = target
    if target != 3:
        st.session_state.pop("_nf_send_confirmation_batch", None)
        st.session_state.pop("nf_remote_confirm_sent_files", None)


def _render_nf_flow_header(stage: int) -> None:
    labels = {
        1: "PRÉ-NOTAS E BASE",
        2: "DOCUMENTOS FISCAIS",
        3: "CONFERÊNCIA E GERAÇÃO",
        4: "ENVIO E ACOMPANHAMENTO",
    }
    st.markdown(
        f"""<div style="display:flex;align-items:center;justify-content:space-between;
        gap:1rem;padding:.72rem .9rem;margin:0 0 1rem;background:#fff;
        border:1px solid #e5e8ee;border-radius:12px;box-shadow:0 3px 12px rgba(15,23,42,.035)">
        <div><div style="font-size:.64rem;font-weight:900;letter-spacing:.07em;color:#ef4444">
        ETAPA {stage} DE 4</div><div style="font-size:.96rem;font-weight:900;color:#111827">
        {labels.get(stage, "")}</div></div>
        <div style="font-size:.72rem;color:#64748b;font-weight:700">FLUXO GUIADO</div></div>""",
        unsafe_allow_html=True,
    )


def _audit_selected_nf_batch(selected: pd.DataFrame, processed: pd.DataFrame) -> dict:
    """Reconcilia NFs selecionadas e vinculadas sem inventar documentos ausentes.

    O número identifica a NF; quando ambos os lados fornecem CNPJ completo,
    também é exigida igualdade de CNPJ, impedindo vínculos cruzados.
    """
    expected = selected if isinstance(selected,pd.DataFrame) else pd.DataFrame()
    actual = processed if isinstance(processed,pd.DataFrame) else pd.DataFrame()
    requested=[]
    available=[]
    for _,row in expected.iterrows():
        nf=normalized_nf(row.get("numero_nf"))
        cnpj=digits_only(row.get("cnpj"))
        if nf and (nf,cnpj) not in requested:
            requested.append((nf,cnpj))
    for _,row in actual.iterrows():
        nf=normalized_nf(row.get("numero_nf"))
        cnpj=digits_only(row.get("cnpj_fornecedor") or row.get("cnpj"))
        if nf:
            available.append((nf,cnpj))
    missing=[]
    covered_indices=set()
    for nf,cnpj in requested:
        hits=[
            idx for idx,(found_nf,found_cnpj) in enumerate(available)
            if found_nf==nf
            and not (len(cnpj)==14 and len(found_cnpj)==14 and cnpj!=found_cnpj)
        ]
        if len(hits)==1 and hits[0] not in covered_indices:
            covered_indices.add(hits[0])
        else:
            missing.append({
                "NF":nf,"CNPJ":cnpj,
                "SITUAÇÃO":"VÍNCULO AMBÍGUO" if hits else "SEM DOCUMENTO VINCULADO",
            })
    extras=[
        {"NF":nf,"CNPJ":cnpj,"SITUAÇÃO":"FORA DA SELEÇÃO ATIVA"}
        for i,(nf,cnpj) in enumerate(available) if i not in covered_indices
    ]
    return {
        "selecionadas":len(requested),
        "vinculadas":len(covered_indices),
        "faltantes":missing,
        "extras":extras,
    }


def _selected_nf_selection_gaps() -> list[str]:
    """Identifica NFs selecionadas que sumiram da base pendente entre etapas."""
    active=set(st.session_state.get("nf_selected_flow_keys") or set())
    # A base dinâmica de pendências pode ocultar a NF após processamento.
    # Somente a remoção real da base original caracteriza seleção ausente.
    base=st.session_state.get("pre_notes")
    available={
        flow_nf_key(row)
        for _,row in base.iterrows()
        if flow_nf_key(row)
    } if isinstance(base,pd.DataFrame) and not base.empty else set()
    return sorted(active-available)


def _show_nf_batch_audit(audit:dict) -> None:
    st.markdown("#### CONFERÊNCIA DO LOTE")
    _inactive_keys=_selected_nf_selection_gaps()
    a,b,c=st.columns(3)
    a.metric("NFs SELECIONADAS",audit["selecionadas"]+len(_inactive_keys))
    b.metric("NFs VINCULADAS",audit["vinculadas"])
    c.metric("SEM VÍNCULO / FORA DA BASE",len(audit["faltantes"])+len(_inactive_keys))
    if _inactive_keys:
        st.error(
            f"{len(_inactive_keys)} NF(s) selecionada(s) não estão mais na base "
            "de pré-notas pendentes desta sessão. Revise o vínculo, o status "
            "de envio e a gravação da inclusão manual."
        )
        with st.expander("VER SELEÇÕES AUSENTES DA BASE",expanded=False):
            st.dataframe(pd.DataFrame({"CHAVE DA SELEÇÃO":_inactive_keys}),
                hide_index=True,use_container_width=True)
    if audit["faltantes"]:
        st.warning(
            f"{len(audit['faltantes'])} NF(s) selecionada(s) ainda "
            "não aparecem entre os documentos vinculados. "
            "Elas continuam no lote e precisam de XML/PDF ou tratativa de vínculo."
        )
        _setta_dataframe(pd.DataFrame(audit["faltantes"]),
            use_container_width=True,hide_index=True)
    if audit["extras"]:
        st.error(
            "Existem documentos analisados fora da seleção ativa ou "
            "com vínculo duplicado. Corrija antes da geração."
        )
        with st.expander(f"VER DOCUMENTOS FORA DA SELEÇÃO ({len(audit['extras'])})",
                         expanded=False):
            _setta_dataframe(pd.DataFrame(audit["extras"]),
                use_container_width=True,hide_index=True)


def _activate_nf_document_batch(selection: set[str]) -> bool:
    """Congela o lote aprovado antes de qualquer alteração no histórico.

    O conjunto da etapa 2/3 não pode depender do filtro dinâmico de pendências
    depois que PDFs são gerados ou registrados.
    """
    keys = {str(key) for key in selection if str(key).strip()}
    base = st.session_state.get("pre_notes")
    if not keys or not isinstance(base, pd.DataFrame) or base.empty:
        return False
    snapshot = base.loc[base.apply(flow_nf_key, axis=1).isin(keys)].copy()
    found = set(snapshot.apply(flow_nf_key, axis=1))
    if not keys.issubset(found):
        return False

    previous = set(st.session_state.get("nf_stage2_batch_keys") or set())
    if keys != previous:
        st.session_state.analysis = pd.DataFrame()
        st.session_state.pdfs = {}
        st.session_state.zip_outputs = {}
        st.session_state.prefilter_rejected = []
        st.session_state.prefilter_resolved = []
        st.session_state.prefilter_files = {}
        st.session_state.prefilter_stats = {}
        st.session_state.cte_links = []
        st.session_state.cte_auxiliary_remessas = {}
        st.session_state.cte_rejected = []
        st.session_state.cte_outputs = {}
        st.session_state.cte_ignored_non_setta = []
        st.session_state.document_ignored_items = []
        st.session_state.document_link_stats = {}
        st.session_state.document_upload_cache = []
        st.session_state.document_reprocess_needed = False
        # CNPJ conferido manualmente vale apenas para o lote em questão.
        st.session_state.nf_stage2_manual_cnpjs = {}
        st.session_state.nf_stage2_search_started = False
        st.session_state.pop("nf_xml_auto_signature", None)
        st.session_state.pop("nf_xml_auto_stats", None)
        st.session_state.nf_documents_analyzed_signature = ""
        st.session_state.nf_documents_current_signature = ""
        st.session_state.pop("pending_fiscal_documents", None)

    st.session_state.nf_selected_flow_keys = set(keys)
    st.session_state.nf_stage2_batch_keys = set(keys)
    st.session_state.nf_stage2_batch_snapshot = snapshot.reset_index(drop=True)
    st.session_state.nf_stage1_selection = set(keys)
    st.session_state.nf_stage1_selection_saved = True
    _set_nf_flow_stage(2)
    return True


def _apply_stage2_manual_cnpjs(frame: pd.DataFrame, overrides: dict) -> pd.DataFrame:
    """Aplica identificações fiscais conferidas só no snapshot do lote atual.

    Não persiste no Protheus/cadastro; recusa substituir CNPJ já confirmado
    por um valor conflitante.
    """
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return pd.DataFrame()
    result = frame.copy()
    if not overrides:
        return result
    if "cnpj" not in result.columns:
        result["cnpj"] = ""
    for idx, row in result.iterrows():
        verified_cnpj = digits_only(overrides.get(flow_nf_key(row)))
        existing_cnpj = digits_only(row.get("cnpj"))
        if (
            valid_cnpj(verified_cnpj)
            and (not valid_cnpj(existing_cnpj) or existing_cnpj == verified_cnpj)
        ):
            result.at[idx, "cnpj"] = verified_cnpj
    return result


def selected_pending_pre_notes() -> pd.DataFrame:
    selected = set(st.session_state.get("nf_selected_flow_keys") or set())
    if not selected:
        return pd.DataFrame()

    # Referência fiscal do lote atual. Não retirar notas automaticamente após
    # um processamento mudar o status da tabela de histórico.
    snapshot = st.session_state.get("nf_stage2_batch_snapshot")
    if isinstance(snapshot, pd.DataFrame) and not snapshot.empty:
        selected_snapshot = snapshot.loc[
            snapshot.apply(flow_nf_key, axis=1).isin(selected)
        ].copy().reset_index(drop=True)
        return _apply_stage2_manual_cnpjs(
            selected_snapshot, st.session_state.get("nf_stage2_manual_cnpjs") or {}
        )

    # Compatibilidade com sessões antigas, antes da migração do fluxo.
    base = st.session_state.get("pre_notes")
    if not isinstance(base, pd.DataFrame) or base.empty:
        return pd.DataFrame()
    selected_base = base.loc[
        base.apply(flow_nf_key, axis=1).isin(selected)
    ].copy().reset_index(drop=True)
    return _apply_stage2_manual_cnpjs(
        selected_base, st.session_state.get("nf_stage2_manual_cnpjs") or {}
    )


def current_pending_pre_notes() -> pd.DataFrame:
    """Retorna exatamente a base ainda pendente na tela de Pré-notas pendentes."""
    base = st.session_state.pre_notes
    if not isinstance(base, pd.DataFrame) or base.empty:
        return pd.DataFrame()

    pending = _filter_excluded_nfs(base)
    excluded_keys = set(st.session_state.get("excluded_flow_keys") or set())
    if excluded_keys:
        pending = pending[
            ~pending.apply(flow_nf_key, axis=1).isin(excluded_keys)
        ].copy()

    processed = current_process_records_for_tests()

    processed_pairs: list[tuple[str, str]] = []
    legacy_processed_keys = set()

    if isinstance(processed, pd.DataFrame) and not processed.empty:
        for _, row in processed.iterrows():
            nf = normalized_nf(row.get("numero_nf"))
            supplier = str(row.get("fornecedor_padrao") or "").strip()
            if nf and supplier:
                processed_pairs.append((nf, supplier))

            # Compatibilidade apenas com lotes antigos da sessão.
            legacy_key = pre_note_key(
                row.get("numero_nf"),
                row.get("cnpj_fornecedor"),
            )
            if legacy_key:
                legacy_processed_keys.add(legacy_key)

    def already_processed(row) -> bool:
        nf = normalized_nf(row.get("numero_nf"))
        pre_supplier = pre_supplier_name(row)

        if nf and pre_supplier:
            matching_suppliers = [
                processed_supplier
                for processed_nf, processed_supplier in processed_pairs
                if processed_nf == nf
            ]
            if matching_suppliers:
                exact = any(
                    supplier_validation_name(pre_supplier)
                    == supplier_validation_name(processed_supplier)
                    for processed_supplier in matching_suppliers
                )
                if exact:
                    return True

                best_score = max(
                    supplier_similarity(pre_supplier, processed_supplier)
                    for processed_supplier in matching_suppliers
                )
                # Simples coincidência de uma palavra não significa que
                # a NF já foi processada por este fornecedor.
                if best_score >= 88:
                    return True

        legacy_key = pre_note_key(
            row.get("numero_nf"),
            row.get("cnpj"),
        )
        return bool(legacy_key and legacy_key in legacy_processed_keys)

    processed_mask = pending.apply(already_processed, axis=1)
    return pending[~processed_mask].copy().reset_index(drop=True)


def pending_document_group_key(pre_row: pd.Series | dict) -> str:
    nf = normalized_nf(pre_row.get("numero_nf"))
    supplier = supplier_validation_name(pre_supplier_name(pre_row))
    cnpj = digits_only(pre_row.get("cnpj"))
    return f"{nf}|{supplier or cnpj}" if nf else ""


def _xml_prefilter_identity(xml_data: dict) -> dict:
    supplier_read = str(xml_data.get("fornecedor_lido") or "").strip()
    supplier_match = match_supplier(
        str(xml_data.get("cnpj_fornecedor") or ""),
        supplier_read,
        st.session_state.suppliers,
    )
    supplier_standard = str(
        supplier_match.get("nome_padrao") or supplier_read
    ).strip()
    return {
        "numero_nf": normalized_nf(xml_data.get("numero_nf")),
        "cnpj_fornecedor": str(xml_data.get("cnpj_fornecedor") or ""),
        "fornecedor_lido": supplier_read,
        "fornecedor_padrao": supplier_standard,
    }


def _build_hybrid_nf_document(group: dict) -> tuple[dict, dict]:
    """Monta uma única NF processada usando XML, PDF ou a combinação dos dois."""
    pre_row = group["pre"]
    xml_item = group["xmls"][0] if group.get("xmls") else None
    pdf_item = group["pdfs"][0] if group.get("pdfs") else None

    pdf_result = None
    if pdf_item:
        pdf_result = process_nf_pdf(
            pdf_item["name"],
            pdf_item["raw"],
            st.session_state.suppliers,
            ocr_fallback=True,
        )

    if pdf_result is not None:
        # O PDF pode complementar leitura/validação, mas nunca prevalece como
        # arquivo-base quando também existe XML.
        row = pdf_result.to_dict()

        # O CNPJ fiscal prevalece sobre qualquer associação aproximada por nome.
        # Isso evita atribuir uma NF a outro fornecedor com razão social parecida.
        _pdf_cnpj = digits_only(row.get("cnpj_fornecedor"))
        _pdf_exact_supplier = supplier_name_from_cnpj(_pdf_cnpj)
        if _pdf_exact_supplier:
            row["fornecedor_padrao"] = _pdf_exact_supplier
            row["metodo_fornecedor"] = "CNPJ exato"
        elif len(_pdf_cnpj) == 14:
            _pdf_emitter = str(row.get("fornecedor_lido") or "").strip()
            if _pdf_emitter:
                row["fornecedor_padrao"] = _pdf_emitter
            row["metodo_fornecedor"] = "CNPJ não cadastrado - conferir"

        # Natureza interna não é aceita do PDF/carimbo antigo. Ela será
        # preenchida exclusivamente pela carga de Nota Fiscal (STSUP01).
        row["natureza"] = ""
        row["natureza_origem"] = ""
    elif xml_item is not None:
        row = {
            "file_id": uuid.uuid4().hex[:16],
            "arquivo_original": xml_item["name"],
            "tipo": "NF-e",
            "chave_nfe": "",
            "numero_nf": "",
            "serie": "",
            "cnpj_fornecedor": "",
            "fornecedor_lido": "",
            "fornecedor_padrao": "",
            "vencimento": None,
            "natureza": "",
            "metodo_fornecedor": "",
            "confianca": 0,
            "leitura": "XML",
            "status": "REVISAR",
            "nome_sugerido": "",
            "observacao": "",
        }
    else:
        raise ValueError("O PDF não pôde ser interpretado e não há XML correspondente.")

    # Regra de precedência do documento visual:
    # XML presente -> DANFE reconstruída exclusivamente do XML.
    # Sem XML -> preserva o PDF recebido como base.
    if xml_item is not None:
        output_bytes = generate_danfe_pdf(xml_item["raw"])
        source_name = xml_item["name"]
    else:
        output_bytes = pdf_item["raw"]
        source_name = pdf_item["name"]

    notes = []
    source_mode = "PDF"

    if xml_item:
        xml_data = xml_item["data"]
        source_mode = "XML + PDF" if pdf_item else "XML"

        supplier_read = str(xml_data.get("fornecedor_lido") or "").strip()
        _xml_cnpj = digits_only(xml_data.get("cnpj_fornecedor"))
        _xml_exact_supplier = supplier_name_from_cnpj(_xml_cnpj)
        pre_supplier = pre_supplier_name(pre_row)

        if _xml_exact_supplier:
            supplier_standard = _xml_exact_supplier
            supplier_method = "CNPJ exato"
            supplier_score = 100
        elif len(_xml_cnpj) == 14:
            supplier_standard = supplier_read or pre_supplier
            supplier_method = "CNPJ não cadastrado - emitente do XML"
            supplier_score = 0
        else:
            supplier_match = match_supplier(
                "",
                supplier_read,
                st.session_state.suppliers,
            )
            supplier_standard = str(
                supplier_match.get("nome_padrao")
                or supplier_read
                or pre_supplier
            ).strip()
            supplier_method = str(
                supplier_match.get("metodo") or "Nome do XML"
            )
            supplier_score = int(supplier_match.get("score") or 0)

        row["numero_nf"] = normalized_nf(xml_data.get("numero_nf"))
        row["serie"] = str(xml_data.get("serie") or "").strip()
        row["chave_nfe"] = str(xml_data.get("chave_nfe") or "").strip()
        row["cnpj_fornecedor"] = str(xml_data.get("cnpj_fornecedor") or "").strip()
        row["fornecedor_lido"] = supplier_read
        row["fornecedor_padrao"] = supplier_standard
        row["destinatario"] = str(xml_data.get("destinatario") or "").strip()
        row["cnpj_destinatario"] = digits_only(
            xml_data.get("cnpj_destinatario")
        )
        row["empresa_sigla"] = company_sigla_from_document(
            row["destinatario"],
            row["cnpj_destinatario"],
        )
        row["metodo_fornecedor"] = f"XML + {supplier_method}"
        row["confianca"] = max(
            int(row.get("confianca") or 0),
            98 if supplier_score == 100 else 88,
        )

        xml_due = xml_data.get("vencimento")
        if xml_due:
            row["vencimento"] = xml_due
            notes.append("Vencimento obtido das duplicatas do XML.")
        elif pdf_result is not None and row.get("vencimento"):
            notes.append("Vencimento mantido da leitura do PDF.")

        natureza_fiscal = str(xml_data.get("natureza_fiscal") or "").strip()
        if natureza_fiscal:
            notes.append(
                f"Natureza fiscal do XML: {natureza_fiscal}. "
                "Ela não substitui a natureza interna operacional."
            )

        status_code = str(xml_data.get("status_codigo") or "").strip()
        row["xml_status_codigo"] = status_code
        if status_code == "100":
            notes.append("Identidade fiscal confirmada pelo XML autorizado.")
        elif status_code:
            notes.append(
                f"XML com status {status_code} - {xml_data.get('status_motivo') or ''}."
            )
        else:
            notes.append("XML sem protocolo de autorização identificado.")

        if pdf_item:
            row["arquivo_original"] = f"{pdf_item['name']} + {xml_item['name']}"
        else:
            row["arquivo_original"] = xml_item["name"]

    if not str(row.get("empresa_sigla") or "").strip() and pdf_item is not None:
        try:
            pdf_text, _ = extract_pdf_text(
                pdf_item["raw"],
                ocr_fallback=False,
            )
        except Exception:
            pdf_text = ""
        row["empresa_sigla"] = company_sigla_from_pdf_text(
            pdf_text,
        )

    row["origem_dados"] = source_mode
    row["pre_nota_data"] = normalized_business_date(pre_row.get("data_pre_nota"))
    row["pre_nota_recebedor"] = str(pre_row.get("recebedor") or "").strip()
    row["pre_nota_fornecedor"] = pre_supplier_name(pre_row)
    row["pre_nota_cnpj"] = digits_only(pre_row.get("cnpj"))
    row["leitura"] = source_mode

    # Natureza, CR e Desc. CR vêm da própria carga STSUP01 usada no Impacto MRP.
    # Esses são exatamente os campos que antes compunham o carimbo manual.
    operational = operational_fields_from_nf_load(pre_row, row)
    if operational.get("natureza"):
        row["natureza"] = str(operational["natureza"]).strip().upper()
        row["natureza_origem"] = str(operational.get("source") or "CARGA NF")
    row["cr"] = str(operational.get("cr") or "").strip()
    row["desc_cr"] = str(operational.get("desc_cr") or "").strip()

    # O carimbo é aplicado somente na geração final dos arquivos, depois
    # das tratativas. Assim qualquer correção de Natureza/CR/Desc. CR é
    # refletida no PDF que efetivamente sai no ZIP.
    notes.append(
        "Dados do carimbo operacional preparados a partir da carga de NFs."
    )
    row["observacao"] = " ".join(
        value
        for value in [
            str(row.get("observacao") or "").strip(),
            *notes,
        ]
        if value
    ).strip()

    required = bool(
        normalized_nf(row.get("numero_nf"))
        and valid_cnpj(digits_only(row.get("cnpj_fornecedor")))
        and str(row.get("fornecedor_padrao") or "").strip()
        and row.get("vencimento")
        and str(row.get("natureza") or "").strip()
        and str(row.get("pre_nota_recebedor") or "").strip()
    )
    if required and xml_item and str(xml_item["data"].get("status_codigo") or "") == "100":
        row["status"] = "APROVADO"

    row["nome_sugerido"] = build_final_name(
        row.get("vencimento"),
        row.get("numero_nf"),
        row.get("fornecedor_padrao"),
    )

    # ID próprio do registro final para evitar colisão quando PDF + XML são combinados.
    row["file_id"] = uuid.uuid4().hex[:16]

    stored = {
        "name": source_name,
        "bytes": output_bytes,
        "origem": source_mode,
    }
    return row, stored



def render_mrp_background_feed() -> None:
    """Alimenta o cálculo de impacto MRP sem expor a grade técnica ao operador."""
    show_flash("_flash_mrp")
    st.markdown("### Relatórios para cálculo de impacto MRP")
    st.caption(
        "O resultado é usado automaticamente na priorização das NFs. "
        "A tabela técnica de Impacto MRP não é exibida no fluxo operacional."
    )

    material_file = st.file_uploader(
        "Relatório de Materiais",
        type=["xlsx", "xltx", "xls", "csv"],
        key="process_feed_mrp_materials",
    )
    nf_file = st.file_uploader(
        "Relatório de NFs / STSUP01",
        type=["xlsx", "xltx", "xls", "csv"],
        key="process_feed_mrp_entries",
    )

    if st.button(
        "PROCESSAR RELATÓRIOS MRP",
        type="primary",
        use_container_width=True,
        disabled=not bool(material_file and nf_file),
        key="process_feed_mrp_process",
    ):
        try:
            with st.spinner("Calculando impacto MRP e atualizando prioridades..."):
                materials, mat_stats = _clean_mrp_materials_cached(
                    material_file.getvalue(),
                    material_file.name,
                )
                entries, nf_stats = _clean_mrp_nf_cached(
                    nf_file.getvalue(),
                    nf_file.name,
                    now_local().date().isoformat(),
                )
                launch_report = _extract_launch_report_cached(
                    nf_file.getvalue(),
                    nf_file.name,
                )
                detail, summary, impact_stats = _build_mrp_impact(materials, entries)

                st.session_state.mrp_impact_detail = detail.copy()
                st.session_state.mrp_priority_summary = summary.copy()
                st.session_state.mrp_db_loaded = True
                st.session_state.mrp_priority_stats = {
                    **mat_stats,
                    **nf_stats,
                    **impact_stats,
                }
                st.session_state.mrp_priority_files = (
                    material_source_name,
                    nf_file.name,
                )
                st.session_state.mrp_ignored_records = []

                high = (
                    summary[summary["prioridade"].eq("ALTA")].copy()
                    if isinstance(summary, pd.DataFrame) and not summary.empty
                    else pd.DataFrame()
                )
                st.session_state.priority_date_nf_keys = set(
                    high.get("data_nf", pd.Series(dtype=str)).dropna().astype(str).tolist()
                )
                st.session_state.priority_nf_doc_keys = set()
                st.session_state.priority_nf_keys = set()
                st.session_state.priority_nf_numbers = set(
                    high.get("numero_nf", pd.Series(dtype=str)).dropna().astype(str).tolist()
                )

                if not st.session_state.analysis.empty:
                    st.session_state.analysis = apply_cross_checks(
                        st.session_state.analysis
                    )

                persisted = persist_mrp_current()
                if db.configured() and not bool(persisted.get("ok", False)):
                    raise RuntimeError("O Supabase não confirmou a gravação da carga MRP.")
                st.session_state["last_launch_reconciliation"] = (
                    reconcile_launch_report(launch_report)
                )

            set_flash(
                "_flash_mrp",
                "success",
                (
                    f"Cálculo MRP atualizado: {len(summary)} NF(s) avaliadas; "
                    f"{len(high)} com prioridade ALTA."
                ),
            )
            st.rerun()
        except Exception as exc:
            st.error(f"Falha ao calcular impacto MRP: {exc}")

    summary = st.session_state.get("mrp_priority_summary")
    if isinstance(summary, pd.DataFrame) and not summary.empty:
        high_count = int(
            summary["prioridade"].fillna("").astype(str).str.upper().eq("ALTA").sum()
        )
        st.success(
            f"Impacto MRP carregado: {len(summary)} NF(s) avaliadas, "
            f"{high_count} prioridade(s) ALTA."
        )
    else:
        st.info("Nenhum cálculo MRP carregado.")


def render_pre_notes_feed() -> None:
    show_flash("_flash_pre")
    st.markdown("### Validação de pré-notas")
    show_last_update("pre")
    st.write(
        "Formato validado: A = Data, B = Recebedor, C = Número da NF, D = Fornecedor, E = CNPJ e F = Status. "
        "Somente registros com status **Pré-nota lançada** entram na base. "
        "Carregue o arquivo, valide a prévia e confirme a carga."
    )

    upload = st.file_uploader(
        "Relatório de pré-notas",
        type=["csv", "xlsx", "xls", "xlt", "xltx"],
        key="prenota_file",
    )

    if upload:
        st.caption(
            f"Arquivo selecionado: {upload.name} — {len(upload.getvalue()) / 1024 / 1024:.1f} MB"
        )
        validate_pre = st.button(
            "VALIDAR RELATÓRIO DE PRÉ-NOTAS",
            type="primary",
            use_container_width=True,
            key="validate_pre_import",
        )

        if validate_pre:
            try:
                with st.spinner("Lendo e validando pré-notas..."):
                    temp, sheets = read_uploaded_table(upload, header_row=None)
                    if temp.shape[1] < 6:
                        raise ValueError("O relatório precisa ter pelo menos as colunas A até F.")

                    normalized = pd.DataFrame({
                        "data_pre_nota": pd.to_datetime(
                            temp.iloc[:, 0], errors="coerce", dayfirst=True
                        ).dt.date,
                        "recebedor": temp.iloc[:, 1].fillna("").astype(str).str.strip(),
                        "numero_nf": temp.iloc[:, 2].map(normalized_nf),
                        "fornecedor": temp.iloc[:, 3].fillna("").astype(str).str.strip(),
                        "cnpj": temp.iloc[:, 4].map(digits_only),
                        "status": temp.iloc[:, 5].fillna("").astype(str).str.strip(),
                    })
                    normalized["status_normalizado"] = normalized["status"].map(normalize_text)

                    only_pre = normalized[
                        normalized["status_normalizado"].eq("PRE-NOTA LANCADA")
                    ].copy()
                    only_pre["cnpj_valido"] = only_pre["cnpj"].map(valid_cnpj)
                    only_pre["fornecedor_valido"] = (
                        only_pre["fornecedor"].fillna("").astype(str).str.strip().ne("")
                    )
                    only_pre["data_valida"] = only_pre["data_pre_nota"].notna()

                    invalid_count = int(
                        (
                            only_pre["numero_nf"].eq("")
                            | ~only_pre["fornecedor_valido"]
                            | ~only_pre["data_valida"]
                        ).sum()
                    )

                    preview = only_pre[
                        only_pre["numero_nf"].ne("")
                        & only_pre["fornecedor_valido"]
                        & only_pre["data_valida"]
                    ].copy()
                    preview = (
                        preview.sort_values(
                            ["data_pre_nota", "numero_nf"],
                            ascending=[False, True],
                            na_position="last",
                        )
                        .drop_duplicates(
                            ["data_pre_nota", "numero_nf", "fornecedor"],
                            keep="last",
                        )
                        .drop(
                            columns=[
                                "status_normalizado",
                                "cnpj_valido",
                                "fornecedor_valido",
                                "data_valida",
                            ],
                            errors="ignore",
                        )
                        .reset_index(drop=True)
                    )

                    st.session_state.pre_import_preview = preview
                    st.session_state.pre_import_invalid_count = invalid_count
                    st.session_state.pre_import_name = upload.name

                set_flash(
                    "_flash_pre",
                    "success" if not preview.empty else "warning",
                    (
                        f"Relatório validado: {len(preview)} pré-nota(s) válida(s). "
                        f"Confira a tabela abaixo antes de confirmar a carga."
                        if not preview.empty
                        else "Relatório processado, mas nenhuma Pré-nota lançada válida foi encontrada."
                    ),
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Falha ao interpretar relatório: {exc}")

    preview = st.session_state.get("pre_import_preview")
    invalid_count = int(st.session_state.get("pre_import_invalid_count") or 0)
    preview_name = str(st.session_state.get("pre_import_name") or "")

    if isinstance(preview, pd.DataFrame) and not preview.empty:
        st.markdown(f"#### Conferência da carga — {preview_name}")
        if invalid_count:
            st.warning(
                f"{invalid_count} registro(s) sem Data, NF ou Fornecedor válido foram ignorados na validação."
            )

        _setta_dataframe(
            preview,
            use_container_width=True,
            hide_index=True,
            column_config={
                "data_pre_nota": st.column_config.DateColumn(
                    "Data", format="DD/MM/YYYY"
                ),
                "numero_nf": "NF",
                "recebedor": st.column_config.TextColumn("RECEBEDOR", width="medium"),
                "cnpj": "CNPJ",
                "fornecedor": st.column_config.TextColumn("FORNECEDOR", width="large"),
                "status": "Status",
            },
        )

        if st.button(
            "CONFIRMAR E APLICAR CARGA",
            type="primary",
            use_container_width=True,
            key="replace_pre_import",
        ):
            try:
                st.session_state.pre_notes = preview.copy()

                if SAVE_NF_HISTORY and db.configured():
                    rows = []
                    for _, row in preview.iterrows():
                        rows.append({
                            "numero_nf": row["numero_nf"],
                            "cnpj": row["cnpj"],
                            "fornecedor": str(row.get("fornecedor") or "").strip(),
                            "recebedor": str(row.get("recebedor") or "").strip(),
                            "status": row["status"],
                            "data_pre_nota": (
                                row["data_pre_nota"].isoformat()
                                if isinstance(row["data_pre_nota"], date)
                                else None
                            ),
                            "natureza": "",
                        })
                    result = db.replace_pre_notes(rows, preview_name or "relatorio")
                    message = (
                        f"Carga confirmada: "
                        f"{int(result.get('registros', len(rows)))} registro(s) gravado(s)."
                    )
                elif not SAVE_NF_HISTORY:
                    message = (
                        f"Carga confirmada para testes: {len(preview)} registro(s) aplicados "
                        "somente nesta sessão. Nada foi gravado no Supabase."
                    )
                else:
                    message = f"Carga confirmada: {len(preview)} registro(s) aplicados nesta sessão."

                if not st.session_state.analysis.empty:
                    st.session_state.analysis = apply_cross_checks(
                        st.session_state.analysis
                    )

                set_flash("_flash_pre", "success", message)
                # Limpa somente a prévia para o menu voltar ao estado enxuto.
                st.session_state.pre_import_preview = pd.DataFrame()
                st.session_state.pre_import_invalid_count = 0
                st.session_state.pre_import_name = ""
                st.rerun()
            except Exception as exc:
                st.error(f"Falha ao aplicar base de pré-notas: {exc}")

    elif not st.session_state.pre_notes.empty:
        st.success(
            f"Carga atual confirmada: {len(st.session_state.pre_notes)} pré-nota(s). "
            "A base está disponível para análise e comparação nesta mesma área."
        )
    else:
        st.info("Nenhuma carga de pré-notas confirmada nesta sessão.")



def render_suppliers_feed(upload=None) -> None:
    show_flash("_flash_supplier")
    st.markdown("### Base de fornecedores")
    show_last_update("suppliers")
    st.write(
        "O aplicativo identifica Código, Loja, Razão Social e CNPJ/CPF "
        "pelo cabeçalho, mesmo que as colunas mudem. "
        "No cadastro TOTVS atual: CNPJ/CPF = J e Tipo de contrato = H. "
        "A leitura só começa ao clicar em **Validar base de fornecedores**."
    )

    current = supplier_dataframe(st.session_state.suppliers)
    c1, c2, c3 = st.columns(3)
    c1.metric("Fornecedores atuais", len(current))
    c2.metric(
        "CNPJs válidos",
        int(current["cnpj"].map(valid_cnpj).sum())
        if not current.empty else 0,
    )
    c3.metric(
        "Origem",
        "Supabase"
        if db.configured() and st.session_state.db_synced
        else "Sessão/local",
    )

    if upload is None:
        upload = st.file_uploader(
            "Relatório FORNECEDORES",
            type=["csv", "xlsx", "xls", "xlt", "xltx"],
            key="supplier_import",
        )

    if upload is not None:
        # Uma validação anterior jamais pode substituir uma planilha recém-enviada.
        supplier_bytes = upload.getvalue()
        fingerprint = (upload.name, hashlib.sha256(supplier_bytes).hexdigest())
        if st.session_state.get("supplier_import_fingerprint") != fingerprint:
            st.session_state.supplier_import_preview = pd.DataFrame()
            st.session_state.supplier_import_stats = {}
            st.session_state.supplier_import_conflicts = pd.DataFrame()
            st.session_state.supplier_import_name = ""
            st.session_state.supplier_import_fingerprint = fingerprint
        st.caption(
            f"Arquivo selecionado: {upload.name} — {len(supplier_bytes) / 1024 / 1024:.1f} MB"
        )
        validate_supplier = st.button(
            "VALIDAR BASE DE FORNECEDORES",
            type="primary",
            use_container_width=True,
            key="validate_supplier_import",
        )

        if validate_supplier:
            try:
                with st.spinner("Lendo e validando fornecedores..."):
                    raw, _ = read_uploaded_table(upload, header_row=None)
                    report = validate_supplier_report(raw)
                    clean = report["clean"]
                    conflicts = report["conflicts"]
                    stats = report["stats"]
                    st.session_state.supplier_import_preview = clean
                    st.session_state.supplier_import_stats = stats
                    st.session_state.supplier_import_conflicts = conflicts
                    st.session_state.supplier_import_name = upload.name

                set_flash(
                    "_flash_supplier",
                    "success" if len(clean) else "warning",
                    (
                        f"Base validada: {len(clean)} CNPJ(s) válido(s)."
                        if len(clean)
                        else "Relatório processado, mas nenhum fornecedor válido foi encontrado."
                    ),
                )
                st.rerun()
            except Exception as exc:
                st.error(f"Falha ao interpretar base de fornecedores: {exc}")

    clean = st.session_state.get("supplier_import_preview")
    stats = st.session_state.get("supplier_import_stats") or {}
    conflicts = st.session_state.get("supplier_import_conflicts")
    supplier_name = str(st.session_state.get("supplier_import_name") or "")

    if isinstance(clean, pd.DataFrame) and not clean.empty:
        st.markdown(f"#### Prévia validada — {supplier_name}")
        s1, s2, s3, s4 = st.columns(4)
        s1.metric("Linhas do relatório", stats.get("total", 0))
        s2.metric("CNPJs distintos", stats.get("cnpjs_distintos", 0))
        s3.metric("Registros válidos", stats.get("validos", 0))
        s4.metric("Sem CNPJ válido", stats.get("invalidos", 0))
        columns_used = stats.get("colunas") or {}
        st.caption(
            "COLUNAS IDENTIFICADAS: "
            f"CÓDIGO {columns_used.get('codigo', '—')} · "
            f"LOJA {columns_used.get('loja', '—')} · "
            f"CNPJ/CPF {columns_used.get('cnpj', '—')} · "
            f"TIPO {columns_used.get('tipo', '—')}. "
            f"Cadastros com CPF (11 dígitos), fora desta integração de CNPJ: "
            f"{stats.get('cpfs', 0)}."
        )

        if isinstance(conflicts, pd.DataFrame) and not conflicts.empty:
            st.error(
                f"Há {stats.get('conflitos', 0)} CNPJ(s) vinculados a Razões Sociais diferentes."
            )
            _setta_dataframe(
                conflicts,
                use_container_width=True,
                hide_index=True,
            )

        show_cols = [
            "codigo",
            "loja",
            "cnpj",
            "nome_padrao",
            "nome_fantasia",
            "tipo",
            "aliases",
        ]
        _setta_dataframe(
            clean[show_cols].head(500),
            use_container_width=True,
            hide_index=True,
        )

        can_replace = not (
            isinstance(conflicts, pd.DataFrame) and not conflicts.empty
        )
        if st.button(
            "SUBSTITUIR BASE DE FORNECEDORES",
            type="primary",
            use_container_width=True,
            disabled=not can_replace,
            key="replace_supplier_import",
        ):
            try:
                final = supplier_dataframe(
                    clean[
                        [
                            "cnpj",
                            "nome_padrao",
                            "aliases",
                            "ativo",
                            "codigo",
                            "loja",
                            "nome_fantasia",
                            "tipo",
                        ]
                    ]
                )
                if db.configured():
                    result = db.replace_suppliers(
                        final.to_dict("records"),
                        supplier_name or "fornecedores",
                        stats,
                    )
                    st.session_state.suppliers = final
                    st.session_state.suppliers_db_loaded = True
                    _invalidate_suppliers_cache()
                    message = (
                        f"Base de fornecedores substituída: "
                        f"{int(result.get('fornecedores', len(final)))} registro(s)."
                    )
                else:
                    st.session_state.suppliers = final
                    message = "Base de fornecedores aplicada somente nesta sessão."

                set_flash("_flash_supplier", "success", message)
                st.rerun()
            except Exception as exc:
                st.error(f"Falha ao gravar base de fornecedores: {exc}")



def render_nf_treatment_center() -> None:
    """Central única para todas as decisões operacionais de NF."""
    rejected = [
        item
        for item in (st.session_state.get("prefilter_rejected") or [])
        if bool(item.get("vinculado_base"))
    ]
    # Remove também do estado qualquer sobra antiga sem vínculo com a base.
    st.session_state.prefilter_rejected = rejected
    resolved = list(st.session_state.get("prefilter_resolved") or [])
    file_store = st.session_state.get("prefilter_files") or {}

    section_band(
        "04 · TRATATIVAS",
        "CENTRAL DE TRATATIVAS DE NF",
    )

    if rejected:
        st.markdown("#### ARQUIVOS QUE EXIGEM DECISÃO")
        st.warning(
            f"{len(rejected)} ARQUIVO(S) EXIGEM DECISÃO."
        )

        pending_pre = current_pending_pre_notes()
        target_map = {}
        target_options = [""]
        if isinstance(pending_pre, pd.DataFrame) and not pending_pre.empty:
            for idx, row in pending_pre.iterrows():
                nf = normalized_nf(row.get("numero_nf"))
                supplier = pre_supplier_name(row)
                date_value = normalized_business_date(row.get("data_pre_nota"))
                label = " | ".join(
                    part for part in [
                        f"NF {nf}" if nf else "",
                        supplier,
                        date_value.strftime("%d/%m/%Y") if date_value else "",
                    ]
                    if part
                )
                key = f"{idx}::{label}"
                target_map[key] = row
                target_options.append(key)

        # Se o XML/PDF estiver inválido ou precisar ser corrigido na origem,
        # o operador pode substituir o arquivo aqui mesmo, sem retornar à tela
        # de Processamento de arquivos.
        replace_map = {}
        for item in rejected:
            rid = str(item.get("file_id") or "").strip()
            if not rid:
                continue
            label = (
                f"{item.get('arquivo') or 'Arquivo'}"
                f" | {str(item.get('motivo') or '')[:90]}"
            )
            # Garante rótulos únicos mesmo quando há nomes repetidos.
            replace_map[f"{rid}::{label}"] = rid

        if replace_map:
            with st.expander("SUBSTITUIR XML/PDF CORRIGIDO", expanded=False):
                selected_replace = st.selectbox(
                    "Arquivo que será substituído",
                    list(replace_map.keys()),
                    format_func=lambda value: value.split("::", 1)[-1],
                    key="prefilter_replace_target",
                )
                replacement_file = st.file_uploader(
                    "Selecione o XML ou PDF corrigido",
                    type=["xml", "pdf"],
                    key="prefilter_replacement_file",
                )

                if st.button(
                    "REPROCESSAR ARQUIVO CORRIGIDO",
                    type="primary",
                    use_container_width=True,
                    disabled=not bool(replacement_file),
                    key="reprocess_corrected_file",
                ):
                    file_id = replace_map.get(selected_replace, "")
                    try:
                        raw = replacement_file.getvalue()
                        ext = Path(replacement_file.name).suffix.lower()
                        pending_base = current_pending_pre_notes()
                        if pending_base.empty:
                            raise ValueError(
                                "Não há pré-notas pendentes disponíveis para validar o arquivo."
                            )

                        group = None
                        if ext == ".xml":
                            xml_data = extract_nfe_processing_data(raw)
                            identity = _xml_prefilter_identity(xml_data)
                            match = match_document_to_pre_note(
                                identity,
                                pre_notes=pending_base,
                            )
                            if not match.get("matched"):
                                raise ValueError(
                                    "O XML corrigido ainda não possui correspondência segura "
                                    f"com as pré-notas: {match.get('situacao') or 'SEM CORRESPONDÊNCIA'}."
                                )
                            group = {
                                "pre": match["row"],
                                "xmls": [{
                                    "file_id": file_id,
                                    "name": replacement_file.name,
                                    "raw": raw,
                                    "data": xml_data,
                                    "score": int(match.get("score_fornecedor") or 100),
                                }],
                                "pdfs": [],
                            }
                        elif ext == ".pdf":
                            identity = inspect_nf_pdf_identity(
                                replacement_file.name,
                                raw,
                                st.session_state.suppliers,
                            )
                            match = match_document_to_pre_note(
                                identity,
                                pre_notes=pending_base,
                            )
                            if not match.get("matched"):
                                raise ValueError(
                                    "O PDF corrigido ainda não possui correspondência segura "
                                    f"com as pré-notas: {match.get('situacao') or 'SEM CORRESPONDÊNCIA'}."
                                )
                            group = {
                                "pre": match["row"],
                                "xmls": [],
                                "pdfs": [{
                                    "file_id": file_id,
                                    "name": replacement_file.name,
                                    "raw": raw,
                                    "identity": identity,
                                    "score": int(match.get("score_fornecedor") or 100),
                                }],
                            }
                        else:
                            raise ValueError("Tipo de arquivo não suportado.")

                        row, stored = _build_hybrid_nf_document(group)
                        row["status"] = "REVISAR"
                        row["observacao"] = (
                            (str(row.get("observacao") or "") + " | ")
                            + "ARQUIVO CORRIGIDO E REPROCESSADO PELO OPERADOR"
                        ).strip(" |")

                        current = st.session_state.analysis.copy()
                        appended = pd.DataFrame([row])
                        combined = (
                            pd.concat([current, appended], ignore_index=True)
                            if not current.empty
                            else appended
                        )
                        combined = apply_cross_checks(combined)
                        combined = recalc(combined)
                        st.session_state.analysis = combined
                        st.session_state.pdfs[row["file_id"]] = stored

                        st.session_state.prefilter_files[file_id] = {
                            "name": replacement_file.name,
                            "ext": ext,
                            "raw": raw,
                        }
                        original = next(
                            (
                                item for item in rejected
                                if str(item.get("file_id") or "") == file_id
                            ),
                            {},
                        )
                        resolved_item = dict(original)
                        resolved_item["decisao"] = "ARQUIVO CORRIGIDO E REPROCESSADO"
                        resolved_item["tratado_em"] = now_local().isoformat(timespec="seconds")
                        st.session_state.prefilter_resolved = (
                            list(st.session_state.get("prefilter_resolved") or [])
                            + [resolved_item]
                        )
                        st.session_state.prefilter_rejected = [
                            item for item in rejected
                            if str(item.get("file_id") or "") != file_id
                        ]

                        st.session_state.pop("prefilter_replacement_file", None)
                        st.success("Arquivo corrigido reprocessado e enviado para conferência.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Não foi possível reprocessar o arquivo corrigido: {exc}")

        review_df = pd.DataFrame(rejected).copy()
        if "file_id" not in review_df.columns:
            review_df["file_id"] = ""
        review_df.insert(0, "Decisão", "PENDENTE")
        review_df["Vincular à pré-nota"] = ""

        editor = _setta_data_editor(
            review_df,
            use_container_width=True,
            hide_index=True,
            num_rows="fixed",
            key="prefilter_treatment_editor",
            disabled=[
                col for col in review_df.columns
                if col not in {"Decisão", "Vincular à pré-nota"}
            ],
            column_config={
                "file_id": None,
                "Decisão": st.column_config.SelectboxColumn(
                    "Decisão",
                    options=["PENDENTE", "INCLUIR", "NÃO INCLUIR"],
                    required=True,
                ),
                "Vincular à pré-nota": st.column_config.SelectboxColumn(
                    "Vincular à pré-nota",
                    options=target_options,
                    help="Obrigatório quando a decisão for INCLUIR manualmente.",
                ),
                "arquivo": st.column_config.TextColumn("Arquivo", width="large"),
                "tipo": "Tipo",
                "nf": "NF identificada",
                "fornecedor": st.column_config.TextColumn("Fornecedor identificado", width="large"),
                "motivo": st.column_config.TextColumn("Motivo / atenção necessária", width="large"),
                "aderencia_fornecedor": st.column_config.NumberColumn(
                    "ADERÊNCIA FORNECEDOR",
                    format="%d%%",
                ),
            },
        )

        if st.button(
            "APLICAR DECISÕES DOS ARQUIVOS",
            type="primary",
            use_container_width=True,
            key="apply_prefilter_decisions",
        ):
            remaining = []
            newly_resolved = []
            new_rows = []
            new_store = {}

            for _, decision_row in editor.iterrows():
                decision = str(decision_row.get("Decisão") or "PENDENTE").strip().upper()
                original = {
                    key: decision_row.get(key)
                    for key in ["file_id", "arquivo", "tipo", "nf", "fornecedor", "motivo", "aderencia_fornecedor"]
                }

                if decision == "PENDENTE":
                    remaining.append(original)
                    continue

                if decision == "NÃO INCLUIR":
                    original["decisao"] = "NÃO INCLUIR"
                    original["tratado_em"] = now_local().isoformat(timespec="seconds")
                    newly_resolved.append(original)
                    continue

                target_key = str(decision_row.get("Vincular à pré-nota") or "").strip()
                target_pre = target_map.get(target_key)
                file_id = str(decision_row.get("file_id") or "").strip()
                stored_file = file_store.get(file_id)

                if target_pre is None:
                    original["motivo"] = (
                        str(original.get("motivo") or "")
                        + " | Selecione a pré-nota de destino para incluir."
                    ).strip(" |")
                    remaining.append(original)
                    continue

                if not stored_file:
                    original["motivo"] = (
                        str(original.get("motivo") or "")
                        + " | Arquivo original não está mais disponível nesta sessão."
                    ).strip(" |")
                    remaining.append(original)
                    continue

                try:
                    ext = str(stored_file.get("ext") or "").lower()
                    raw = stored_file.get("raw") or b""
                    group = {
                        "pre": target_pre,
                        "xmls": [],
                        "pdfs": [],
                    }

                    if ext == ".xml":
                        xml_data = extract_nfe_processing_data(raw)
                        group["xmls"].append({
                            "file_id": file_id,
                            "name": stored_file.get("name") or original.get("arquivo") or "arquivo.xml",
                            "raw": raw,
                            "data": xml_data,
                            "score": 100,
                        })
                    elif ext == ".pdf":
                        identity = inspect_nf_pdf_identity(
                            stored_file.get("name") or original.get("arquivo") or "arquivo.pdf",
                            raw,
                            st.session_state.suppliers,
                        )
                        group["pdfs"].append({
                            "file_id": file_id,
                            "name": stored_file.get("name") or original.get("arquivo") or "arquivo.pdf",
                            "raw": raw,
                            "identity": identity,
                            "score": 100,
                        })
                    else:
                        raise ValueError("Tipo de arquivo não suportado para inclusão manual.")

                    row, stored = _build_hybrid_nf_document(group)
                    row["status"] = "REVISAR"
                    row["observacao"] = (
                        (str(row.get("observacao") or "") + " | ")
                        + "INCLUSÃO MANUAL VALIDADA PELO OPERADOR"
                    ).strip(" |")
                    new_rows.append(row)
                    new_store[row["file_id"]] = stored

                    original["decisao"] = "INCLUIR"
                    original["tratado_em"] = now_local().isoformat(timespec="seconds")
                    newly_resolved.append(original)
                except Exception as exc:
                    original["motivo"] = (
                        str(original.get("motivo") or "")
                        + f" | Não foi possível incluir: {exc}"
                    ).strip(" |")
                    remaining.append(original)

            if new_rows:
                current = st.session_state.analysis.copy()
                appended = pd.DataFrame(new_rows)
                combined = (
                    pd.concat([current, appended], ignore_index=True)
                    if not current.empty
                    else appended
                )
                combined = apply_cross_checks(combined)
                combined = recalc(combined)
                st.session_state.analysis = combined
                st.session_state.pdfs.update(new_store)

            st.session_state.prefilter_rejected = remaining
            st.session_state.prefilter_resolved = resolved + newly_resolved
            st.session_state.pop("prefilter_treatment_editor", None)
            st.rerun()

    elif resolved:
        empty_state("NENHUM ARQUIVO AGUARDANDO DECISÃO MANUAL")

    # Conferência, correções, aprovação, geração e download que antes ficavam
    # em Processamento de arquivos agora vivem integralmente nesta central.
    frame = st.session_state.analysis.copy()
    if not frame.empty and "origem_dados" not in frame.columns:
        frame["origem_dados"] = "PDF"
    if frame.empty:
        empty_state("AGUARDANDO DOCUMENTOS ANALISADOS")
    else:
        frame = apply_cross_checks(frame)
        frame = recalc(frame)

        merged = frame.copy()
        pending_mask = treatment_mask(merged)
        pending = merged.loc[pending_mask].copy()
        ready_count = int((~pending_mask).sum())
        priority_count = int(
            merged.get(
                "prioridade_mrp",
                pd.Series(False, index=merged.index),
            )
            .fillna(False)
            .astype(bool)
            .sum()
        )

        st.markdown("### CONFERÊNCIA")
        st.caption(
            f"{len(merged)} NF(s) · {ready_count} PRONTA(S) · "
            f"{len(pending)} TRATATIVA(S) · {priority_count} PRIORIDADE(S)"
        )
        with st.expander("REGRAS DA CONFERÊNCIA", expanded=False):
            st.caption(
                "AJUSTE SOMENTE AS EXCEÇÕES. A NATUREZA É RETORNADA PELO STSUP01."
            )

        with st.expander(
            f"Ver documentos prontos ({int((~pending_mask).sum())})",
            expanded=False,
        ):
            ready_cols = [
                "arquivo_original",
                "origem_dados",
                "numero_nf",
                "fornecedor_padrao",
                "empresa_sigla",
                "vencimento",
                "natureza",
                "nome_sugerido",
                "prioridade_mrp",
            ]
            _setta_dataframe(
                merged.loc[~pending_mask, ready_cols],
                use_container_width=True,
                hide_index=True,
                column_config={
                    "arquivo_original": "Arquivo",
                    "origem_dados": "Origem",
                    "numero_nf": "NF",
                    "fornecedor_padrao": "FORNECEDOR",
                    "empresa_sigla": st.column_config.TextColumn("Empresa"),
                    "vencimento": st.column_config.DateColumn("Vencimento", format="DD/MM/YYYY"),
                    "natureza": "Natureza",
                    "nome_sugerido": "Nome final",
                    "prioridade_mrp": st.column_config.CheckboxColumn("Prioridade"),
                },
            )

        if pending.empty:
            empty_state("SEM TRATATIVAS PENDENTES")
        else:
            st.markdown("### TRATATIVAS NECESSÁRIAS")
            st.warning(
                f"{len(pending)} DOCUMENTO(S) EXIGEM TRATATIVA."
            )

            treatment_cols = [
                "arquivo_original",
                "origem_dados",
                "vencimento",
                "numero_nf",
                "cnpj_fornecedor",
                "fornecedor_padrao",
                "pre_nota_recebedor",
                "empresa_sigla",
                "natureza",
                "status",
                "validacao",
                "observacao",
            ]

            treatment_editor = _setta_data_editor(
                pending[treatment_cols],
                use_container_width=True,
                hide_index=True,
                num_rows="fixed",
                key="treatment_editor",
                disabled=[
                    "arquivo_original",
                    "origem_dados",
                    "natureza",
                    "validacao",
                    "observacao",
                ],
                column_config={
                    "arquivo_original": st.column_config.TextColumn(
                        "ARQUIVO",
                        width="medium",
                    ),
                    "origem_dados": st.column_config.TextColumn(
                        "Origem",
                        width="small",
                    ),
                    "vencimento": st.column_config.DateColumn(
                        "Vencimento",
                        format="DD/MM/YYYY",
                    ),
                    "numero_nf": st.column_config.TextColumn("NF"),
                    "cnpj_fornecedor": st.column_config.TextColumn("CNPJ emitente"),
                    "fornecedor_padrao": st.column_config.TextColumn(
                        "FORNECEDOR",
                        width="large",
                    ),
                    "pre_nota_recebedor": st.column_config.TextColumn(
                        "RECEBEDOR",
                        width="medium",
                    ),
                    "empresa_sigla": st.column_config.SelectboxColumn(
                        "Empresa",
                        options=["SEN", "SEE", "STA"],
                        help="SEN = Energy | SEE = Engenharia | STA = Astec",
                    ),
                    "natureza": st.column_config.TextColumn(
                        "Natureza",
                        width="large",
                        help="Somente leitura. Retornada exclusivamente da carga de Nota Fiscal (STSUP01, coluna Natureza).",
                    ),
                    "status": st.column_config.SelectboxColumn(
                        "Status",
                        options=["REVISAR", "APROVADO"],
                        required=True,
                    ),
                    "validacao": st.column_config.TextColumn(
                        "Pendência",
                        width="medium",
                    ),
                    "observacao": st.column_config.TextColumn(
                        "Leitura automática",
                        width="large",
                    ),
                },
            )

            if st.button(
                "APLICAR CORREÇÕES",
                type="primary",
                use_container_width=True,
                key="apply_treatments",
            ):
                updated = merged.copy()
                editable_cols = [
                    "vencimento",
                    "numero_nf",
                    "cnpj_fornecedor",
                    "fornecedor_padrao",
                    "pre_nota_recebedor",
                    "empresa_sigla",
                    "status",
                ]
                for idx in treatment_editor.index:
                    for col in editable_cols:
                        updated.loc[idx, col] = treatment_editor.loc[idx, col]

                updated["natureza"] = (
                    updated["natureza"]
                    .fillna("")
                    .astype(str)
                    .str.strip()
                    .str.upper()
                )
                updated = apply_cross_checks(updated)
                updated = recalc(updated)

                # Clicar em Aplicar correções representa a confirmação do
                # operador. Se a linha ficou completa após as correções,
                # aprova automaticamente; linhas ainda inválidas continuam
                # como REVISAR pelo recalc.
                for idx in treatment_editor.index:
                    validation = str(
                        updated.loc[idx, "validacao"]
                        if idx in updated.index
                        else ""
                    ).strip()
                    final_name = str(
                        updated.loc[idx, "nome_sugerido"]
                        if idx in updated.index
                        else ""
                    ).strip()
                    if idx in updated.index and not validation and final_name:
                        updated.loc[idx, "status"] = "APROVADO"

                updated = recalc(updated)
                st.session_state.analysis = updated

                # Limpa o estado do editor para a próxima renderização usar
                # exatamente os dados já salvos no DataFrame.
                st.session_state.pop("treatment_editor", None)
                st.rerun()

        merged = st.session_state.analysis.copy()
        merged = apply_cross_checks(merged)
        merged = recalc(merged)
        st.session_state.analysis = merged

        invalid_mask = treatment_mask(merged)
        invalid = merged.loc[invalid_mask].copy()
        duplicate = (
            merged["nome_sugerido"].fillna("").astype(str).str.strip().duplicated(keep=False)
            & merged["nome_sugerido"].fillna("").astype(str).str.strip().ne("")
        )

        st.markdown("### DEFINIÇÃO DE PRIORIDADE")
        st.caption(
            "A prioridade calculada pelo MRP permanece automática. O operador pode "
            "marcar prioridade adicional para qualquer NF antes da geração dos arquivos."
        )
        priority_cols = [
            col for col in [
                "file_id",
                "numero_nf",
                "fornecedor_padrao",
                "empresa_sigla",
                "natureza",
                "prioridade_mrp_base",
                "prioridade_manual",
            ]
            if col in merged.columns
        ]
        priority_view = merged[priority_cols].copy()
        if "prioridade_mrp_base" not in priority_view.columns:
            priority_view["prioridade_mrp_base"] = False
        if "prioridade_manual" not in priority_view.columns:
            priority_view["prioridade_manual"] = False

        with st.form("priority_selection_form"):
            priority_editor = _setta_data_editor(
                priority_view,
                use_container_width=True,
                hide_index=True,
                num_rows="fixed",
                key="priority_selection_editor",
                disabled=[
                    col for col in priority_view.columns
                    if col != "prioridade_manual"
                ],
                column_config={
                    "file_id": None,
                    "numero_nf": "NF",
                    "fornecedor_padrao": st.column_config.TextColumn(
                        "FORNECEDOR",
                        width="large",
                    ),
                    "empresa_sigla": st.column_config.TextColumn(
                        "Empresa",
                        help="SEN = Energy | SEE = Engenharia | STA = Astec",
                    ),
                    "natureza": st.column_config.TextColumn(
                        "Natureza",
                        width="medium",
                    ),
                    "prioridade_mrp_base": st.column_config.CheckboxColumn(
                        "PRIORIDADE MRP",
                        help="Definida automaticamente pelo cálculo do MRP.",
                    ),
                    "prioridade_manual": st.column_config.CheckboxColumn(
                        "Prioridade",
                        help="Marque para adicionar esta NF ao fluxo prioritário.",
                    ),
                },
            )
            save_priorities = st.form_submit_button(
                "SALVAR PRIORIDADES",
                use_container_width=True,
            )

        if save_priorities:
            updated = st.session_state.analysis.copy()
            if "prioridade_manual" not in updated.columns:
                updated["prioridade_manual"] = False

            if "file_id" in priority_editor.columns and "file_id" in updated.columns:
                priority_map = {
                    str(row.get("file_id") or ""): bool(row.get("prioridade_manual"))
                    for _, row in priority_editor.iterrows()
                }
                updated["prioridade_manual"] = updated.apply(
                    lambda row: priority_map.get(
                        str(row.get("file_id") or ""),
                        bool(row.get("prioridade_manual", False)),
                    ),
                    axis=1,
                )

            updated = apply_cross_checks(updated)
            updated = recalc(updated)
            st.session_state.analysis = updated
            st.session_state.pop("priority_selection_editor", None)
            st.rerun()

        if duplicate.any():
            st.error("Há nomes finais duplicados no lote. Os arquivos duplicados precisam ser tratados antes do ZIP.")
        elif not invalid.empty:
            st.info("O botão de geração ficará liberado quando todas as tratativas forem concluídas.")
        else:
            normal = int((~merged["prioridade_mrp"].fillna(False).astype(bool)).sum())
            priority = int(merged["prioridade_mrp"].fillna(False).astype(bool).sum())
            st.success(
                f"Lote aprovado: {normal} documento(s) no fluxo normal e "
                f"{priority} em prioridade."
            )
            with st.expander("PRÉVIA FINAL DOS NOMES", expanded=False):
                _setta_dataframe(
                    merged[
                        [
                            "arquivo_original",
                            "nome_sugerido",
                            "natureza",
                            "prioridade_mrp",
                        ]
                    ],
                    use_container_width=True,
                    hide_index=True,
                    column_config={
                        "arquivo_original": "Arquivo original",
                        "nome_sugerido": "Nome final",
                        "natureza": "Natureza",
                        "prioridade_mrp": st.column_config.CheckboxColumn("PRIORIDADE MRP"),
                    },
                )

        cte_pending_errors = bool(st.session_state.get("cte_rejected") or [])
        if cte_pending_errors:
            st.info(
                "A geração final fica bloqueada enquanto houver CT-e com erro de vínculo ou processamento."
            )

        if st.button(
            "GERAR ARQUIVOS RENOMEADOS E COMPACTADOS",
            type="primary",
            use_container_width=True,
            disabled=(not invalid.empty or duplicate.any() or cte_pending_errors),
        ):
            try:
                outputs, manifest = make_zip_outputs(merged)
                _persist_and_release_nf_zip(outputs, manifest)
                st.rerun()
            except Exception as exc:
                st.error(f"Falha ao gerar ZIP: {exc}")

        if st.session_state.zip_outputs:
            if _expire_stale_nf_zip():
                st.error("ZIP antigo ou divergente invalidado. Gere o lote novamente.")
                return
            _audit = st.session_state.get("last_generation_audit") or {}
            if _audit:
                st.success(
                    "CONFERÊNCIA DA GERAÇÃO · "
                    f"NF: {_audit.get('nf_recebidas', 0)} recebidas → "
                    f"{_audit.get('nf_vinculadas', 0)} vinculadas → "
                    f"{_audit.get('nf_geradas', 0)} geradas · "
                    f"CT-e: {_audit.get('cte_recebidos', 0)} recebidos → "
                    f"{_audit.get('cte_vinculados', 0)} vinculados → "
                    f"{_audit.get('cte_gerados', 0)} gerados"
                )
                _audit_gaps = (
                    int(_audit.get("nf_erros_vinculo", 0))
                    + int(_audit.get("cte_erros_vinculo", 0))
                    + int(_audit.get("cte_desconsiderados_tomador", 0))
                    + int(_audit.get("ignorados", 0))
                )
                if _audit_gaps:
                    st.info(
                        f"{_audit_gaps} documento(s) não chegaram à geração final. "
                        "Consulte o quadro recolhido de documentos não associados "
                        "e as tratativas da etapa de documentos."
                    )
            all_zips_buffer = io.BytesIO()
            with zipfile.ZipFile(
                all_zips_buffer,
                "w",
                compression=zipfile.ZIP_STORED,
            ) as master_zip:
                for zip_name, zip_bytes in st.session_state.zip_outputs.items():
                    master_zip.writestr(zip_name, zip_bytes)

            all_zips_name = (
                f"{now_local():%d-%m-%Y} - TODOS OS ZIPS - NOTAS FISCAIS.zip"
            )
            st.download_button(
                "BAIXAR TODOS OS ZIPs",
                all_zips_buffer.getvalue(),
                file_name=all_zips_name,
                mime="application/zip",
                type="primary",
                use_container_width=True,
                key="download_all_nf_zips",
                on_click="ignore",
            )
            st.caption(
                f"O arquivo acima reúne {len(st.session_state.zip_outputs)} ZIP(s) "
                "gerado(s) nesta carga. Os downloads individuais permanecem disponíveis abaixo."
            )

            for zip_name, zip_bytes in st.session_state.zip_outputs.items():
                st.download_button(
                    f"Baixar {zip_name}",
                    zip_bytes,
                    file_name=zip_name,
                    mime="application/zip",
                    use_container_width=True,
                    key=f"download_{zip_name}",
                    on_click="ignore",
                )



def _refresh_missing_mrp_analysis() -> pd.DataFrame:
    summary = st.session_state.get("mrp_priority_summary")
    pre = st.session_state.get("pre_notes")

    # Recupera os códigos que já existem no DETALHE do STSUP01 para resumos
    # persistidos antes da correção (que descartavam fornecedor_codigo).
    detail = st.session_state.get("mrp_impact_detail")
    supplier_codes = {}
    if isinstance(detail, pd.DataFrame) and not detail.empty:
        for _, row in detail.iterrows():
            _nf = normalized_nf(row.get("numero_nf"))
            _code = _supplier_code_norm(row.get("fornecedor_codigo"))
            if _nf and _code:
                supplier_codes.setdefault(_nf, set()).add(_code)
    rows = []
    if (
        isinstance(summary, pd.DataFrame)
        and not summary.empty
        and isinstance(pre, pd.DataFrame)
        and not pre.empty
    ):
        excluded_keys = set(st.session_state.get("excluded_flow_keys") or set())
        # Índice criado uma única vez por execução. Antes cada NF do MRP
        # varria todas as pré-notas (custo proporcional a MRP x pré-notas).
        # A função de vínculo original continua responsável pela decisão.
        pre_index = {}
        if "numero_nf" in pre.columns:
            pre_number = pre["numero_nf"].map(normalized_nf)
            for nf, indices in pre_number.groupby(pre_number, sort=False).groups.items():
                if nf:
                    pre_index[nf] = pre.loc[indices]
        for _, mrp_row in summary.iterrows():
            if flow_nf_key(mrp_row) in excluded_keys:
                continue
            nf = normalized_nf(mrp_row.get("numero_nf"))
            candidates = pre_index.get(nf)
            match = match_mrp_to_pre_note(
                mrp_row,
                candidates if candidates is not None else pre.iloc[0:0],
            )
            if not match.get("matched"):
                item = mrp_row.to_dict()
                if not _supplier_code_norm(item.get("fornecedor_codigo")):
                    # Só completa quando o número da NF aponta para UM único
                    # código na carga detalhada; divergência continua pendente.
                    _codes = supplier_codes.get(normalized_nf(item.get("numero_nf"))) or set()
                    if len(_codes) == 1:
                        item["fornecedor_codigo"] = next(iter(_codes))
                item["situacao_vinculo"] = str(
                    match.get("situacao") or "AUSENTE NAS PRÉ-NOTAS"
                )
                # Sem pré-nota correspondente não há aderência a calcular.
                # Mostrar 0% nesta situação sugeria comparação malsucedida.
                _score = match.get("score_fornecedor")
                item["score_fornecedor"] = (
                    int(_score) if _score is not None else None
                )
                rows.append(item)

    frame = pd.DataFrame(rows)
    if not frame.empty and "fornecedor_codigo" in frame.columns:
        missing_cnpj = (
            frame.get("cnpj", pd.Series("", index=frame.index))
            .map(digits_only).map(lambda value: not valid_cnpj(value))
        )
        if missing_cnpj.any():
            found, _ = _supplier_cnpj_lookup(frame.loc[missing_cnpj].copy())
            frame.loc[missing_cnpj, "cnpj"] = found
    st.session_state.base_analysis_missing_mrp = frame
    return frame


def render_mrp_missing_pre_treatments(missing: pd.DataFrame | None = None) -> None:
    if not st.session_state.get("base_analysis_ready"):
        return

    if not isinstance(missing, pd.DataFrame):
        missing = _refresh_missing_mrp_analysis()
    if missing.empty:
        return

    section_band(
        "02 · CONFERÊNCIA",
        "MRP × PRÉ-NOTAS",
    )
    st.warning(
        f"{len(missing)} NF(s) EXIGEM REVISÃO DE VÍNCULO ENTRE MRP E PRÉ-NOTAS."
    )

    missing = missing.copy()
    missing["_mrp_key"] = missing.apply(mrp_row_key, axis=1)
    visible_cols = [
        "_mrp_key",
        "data_pre_nota",
        "numero_nf",
        "cnpj",
        "fornecedor_codigo",
        "fornecedor",
        "recebedor",
        "prioridade",
        "data_cm",
        "situacao_vinculo",
        "score_fornecedor",
    ]
    visible_cols = [col for col in visible_cols if col in missing.columns]
    view = missing[visible_cols].copy()
    view["score_fornecedor"] = pd.to_numeric(
        view.get("score_fornecedor", pd.Series(index=view.index, dtype=object)),
        errors="coerce",
    ).astype("Float64")
    view["cadastro_fornecedor"] = (
        view.get("cnpj", pd.Series("", index=view.index))
        .map(digits_only)
        .map(lambda v: "CNPJ IDENTIFICADO" if len(v) == 14 else "CNPJ PENDENTE / VALIDAR LOJA")
    )
    st.caption(
        "ADERÊNCIA À PRÉ-NOTA: só é calculada quando há uma pré-nota "
        "correspondente para comparar. Sem vínculo, o campo fica em branco; "
        "não significa 0% de aderência ao cadastro."
    )
    if "recebedor" not in view.columns:
        view["recebedor"] = ""
    # Seletores fora do formulário disparavam rerun de TODA a página,
    # fechando o expander enquanto o operador marcava algumas NFs.
    base_missing_select_all = bool(
        st.session_state.get("_nf_missing_mrp_select_all", True)
    )
    view.insert(
        0,
        "Selecionar",
        bool(base_missing_select_all),
    )

    with st.form("missing_mrp_protheus_treat_form"):
        edited = _setta_data_editor(
            view,
            use_container_width=True,
            hide_index=True,
            disabled=[
                col for col in view.columns
                if col not in {"Selecionar", "recebedor"}
            ],
            key=(
                f"base_missing_mrp_editor_{int(bool(base_missing_select_all))}_"
                f"{int(st.session_state.get('_nf_missing_mrp_editor_rev') or 0)}"
            ),
            column_config={
                "_mrp_key": None,
                "Selecionar": st.column_config.CheckboxColumn("SELECIONAR"),
                "data_pre_nota": st.column_config.DateColumn(
                    "DATA",
                    format="DD/MM/YYYY",
                ),
                "numero_nf": "NF",
                "cnpj": "CNPJ",
                "fornecedor_codigo": "CÓD. FORNECEDOR",
                "fornecedor": st.column_config.TextColumn(
                    "FORNECEDOR",
                    width="large",
                ),
                "recebedor": st.column_config.TextColumn(
                    "RECEBEDOR",
                    width="medium",
                    help="Obrigatório para adicionar a NF ao fluxo.",
                ),
                "prioridade": "PRIORIDADE",
                "data_cm": st.column_config.DateColumn(
                    "DATA CM",
                    format="DD/MM/YYYY",
                ),
                "situacao_vinculo": st.column_config.TextColumn(
                    "SITUAÇÃO",
                    width="large",
                ),
                "score_fornecedor": st.column_config.NumberColumn(
                    "ADERÊNCIA À PRÉ-NOTA",
                    format="%d%%",
                ),
                "cadastro_fornecedor": st.column_config.TextColumn(
                    "CADASTRO FORNECEDOR", width="medium",
                ),
            },
        )

        selected = edited[
            edited["Selecionar"].fillna(False).astype(bool)
        ].copy()

        action = st.selectbox(
            "TRATATIVA",
            [
                "Escolha uma ação",
                "Adicionar às Pré-notas pendentes",
                "Desconsiderar do cálculo atual",
            ],
            key="base_missing_mrp_action",
        )

        # Em um st.form, as mudanças do editor e da TRATATIVA só chegam ao
        # Python quando o operador envia o formulário. Nunca calcular
        # disabled usando os valores anteriores à submissão.
        submit_mrp_treatment=st.form_submit_button(
            "APLICAR TRATATIVA",
            type="primary",use_container_width=True,
        )
        _mark_col, _unmark_col = st.columns(2)
        mark_all_mrp = _mark_col.form_submit_button(
            "MARCAR TODAS", use_container_width=True,
        )
        unmark_all_mrp = _unmark_col.form_submit_button(
            "DESMARCAR TODAS", use_container_width=True,
        )

    if mark_all_mrp or unmark_all_mrp:
        st.session_state["_nf_missing_mrp_select_all"] = bool(mark_all_mrp)
        st.session_state["_nf_missing_mrp_editor_rev"] = (
            int(st.session_state.get("_nf_missing_mrp_editor_rev") or 0) + 1
        )
        st.session_state["_nf_missing_mrp_keep_open"] = True
        st.rerun()

    if submit_mrp_treatment:
        if selected.empty:
            st.warning("Selecione pelo menos uma NF na tabela para aplicar a tratativa.")
            return
        if action == "Escolha uma ação":
            st.warning("Selecione a tratativa antes de aplicar a ação nas NFs.")
            return
        if action == "Adicionar às Pré-notas pendentes":
            missing_receiver = selected[
                selected["recebedor"]
                .fillna("")
                .astype(str)
                .str.strip()
                .eq("")
            ].copy()
            if not missing_receiver.empty:
                nfs = ", ".join(
                    missing_receiver["numero_nf"]
                    .fillna("")
                    .astype(str)
                    .tolist()
                )
                st.error(
                    "Informe o Recebedor antes de adicionar ao fluxo. "
                    f"NF(s) pendente(s): {nfs}."
                )
                return

            # Busca CNPJ primeiro pelo código fornecedor do STSUP01 no
            # cadastro integrado. Não inventar CNPJ quando houver ambiguidade.
            _resolved_cnpjs, _ = _supplier_cnpj_lookup(selected)
            additions = []
            for _pos, (_, row) in enumerate(selected.iterrows()):
                _cnpj = digits_only(row.get("cnpj"))
                if not valid_cnpj(_cnpj):
                    _cnpj = digits_only(_resolved_cnpjs.iloc[_pos])
                additions.append({
                    "data_pre_nota": normalized_business_date(
                        row.get("data_pre_nota")
                    ),
                    "numero_nf": normalized_nf(row.get("numero_nf")),
                    "cnpj": _cnpj if valid_cnpj(_cnpj) else "",
                    "fornecedor_codigo": _supplier_code_norm(
                        row.get("fornecedor_codigo")
                    ),
                    "fornecedor": str(row.get("fornecedor") or "").strip(),
                    "recebedor": str(row.get("recebedor") or "").strip(),
                    "status": "Pré-nota lançada",
                    "natureza": str(row.get("natureza") or "").strip(),
                    "origem": "Impacto MRP / Protheus",
                })

            current = st.session_state.pre_notes.copy()
            updated = pd.concat(
                [current, pd.DataFrame(additions)],
                ignore_index=True,
                sort=False,
            )
            updated["_nf_key"] = updated["numero_nf"].map(normalized_nf)
            updated["_supplier_norm"] = updated.apply(
                lambda row: supplier_validation_name(
                    pre_supplier_name(row)
                ),
                axis=1,
            )
            updated = (
                updated.drop_duplicates(
                    ["_nf_key", "_supplier_norm"],
                    keep="last",
                )
                .drop(
                    columns=["_nf_key", "_supplier_norm"],
                    errors="ignore",
                )
                .reset_index(drop=True)
            )
            st.session_state.pre_notes = updated
            persist_pre_notes_current("Impacto MRP / Protheus")
            # NF adicionada na tratativa entra no lote ativo, não apenas na base.
            _new_keys = {flow_nf_key(row) for row in additions if flow_nf_key(row)}
            _active_keys = set(st.session_state.get("nf_stage1_selection") or set())
            _active_keys.update(_new_keys)
            st.session_state.nf_stage1_selection = _active_keys
            st.session_state.nf_selected_flow_keys = set(_active_keys)
            st.session_state.nf_stage1_selection_draft = None
            st.session_state.nf_stage1_selection_saved = True
            st.session_state["_nf_stage1_editor_rev"] = (
                int(st.session_state.get("_nf_stage1_editor_rev") or 0) + 1
            )
            st.session_state.document_reprocess_needed = True
            _refresh_missing_mrp_analysis()
            set_flash("_flash_nf","success",
                f"{len(additions)} NF(s) incluída(s) nas pré-notas "
                "e adicionada(s) à seleção ativa do lote.")
            st.rerun()

        if action == "Desconsiderar do cálculo atual":
            _register_excluded_nfs(
                selected.get("numero_nf", pd.Series(dtype=str)).tolist(),
                reason="Desconsiderada do cálculo atual",
                source="MRP",
            )
            ignore_keys = set(
                selected["_mrp_key"]
                .fillna("")
                .astype(str)
                .loc[lambda values: values.ne("")]
                .tolist()
            )

            summary = st.session_state.mrp_priority_summary.copy()
            summary["_mrp_key"] = summary.apply(mrp_row_key, axis=1)
            ignored_rows = summary[
                summary["_mrp_key"].isin(ignore_keys)
            ].copy()
            st.session_state.mrp_priority_summary = (
                summary[
                    ~summary["_mrp_key"].isin(ignore_keys)
                ]
                .drop(columns="_mrp_key", errors="ignore")
                .reset_index(drop=True)
            )

            detail = st.session_state.get("mrp_impact_detail")
            if isinstance(detail, pd.DataFrame) and not detail.empty:
                detail = detail.copy()
                detail["_mrp_key"] = detail.apply(mrp_row_key, axis=1)
                st.session_state.mrp_impact_detail = (
                    detail[
                        ~detail["_mrp_key"].isin(ignore_keys)
                    ]
                    .drop(columns="_mrp_key", errors="ignore")
                    .reset_index(drop=True)
                )

            ignored_log = list(
                st.session_state.get("mrp_ignored_records") or []
            )
            now_ignored = now_local().isoformat(timespec="seconds")
            for _, row in ignored_rows.iterrows():
                item = row.drop(labels=["_mrp_key"], errors="ignore").to_dict()
                item["desconsiderada_em"] = now_ignored
                ignored_log.append(item)
            st.session_state.mrp_ignored_records = ignored_log

            current_summary = st.session_state.mrp_priority_summary
            high = (
                current_summary[
                    current_summary["prioridade"]
                    .fillna("")
                    .astype(str)
                    .str.upper()
                    .eq("ALTA")
                ]
                if not current_summary.empty
                else pd.DataFrame()
            )
            st.session_state.priority_date_nf_keys = set(
                high.get("data_nf", pd.Series(dtype=str))
                .dropna().astype(str).tolist()
            )
            st.session_state.priority_nf_numbers = set(
                high.get("numero_nf", pd.Series(dtype=str))
                .dropna().astype(str).tolist()
            )

            persist_mrp_current()
            _refresh_missing_mrp_analysis()
            st.session_state.pop("base_missing_mrp_editor", None)
            st.rerun()


def render_xml_linking_stage() -> None:
    st.markdown("### Vinculação dos XMLs")

    if not st.session_state.get("base_analysis_ready"):
        st.info(
            "Primeiro execute a análise dos relatórios em Processamento de arquivos."
        )
        return

    missing = _refresh_missing_mrp_analysis()
    if not missing.empty:
        st.info(
            "Resolva primeiro as NFs do MRP sem correspondência segura nas Pré-notas. "
            "A vinculação dos XMLs será liberada depois dessa etapa."
        )
        return

    pending_base = current_pending_pre_notes()
    if pending_base.empty:
        st.success("Não há Pré-notas pendentes aguardando XML.")
        return

    st.caption(
        f"{len(pending_base)} Pré-nota(s) estão aptas para receber XML. "
        "Somente XMLs correspondentes a esse universo serão vinculados."
    )

    xml_stats = st.session_state.get("prefilter_stats") or {}
    ignored_previous = int(xml_stats.get("ignorados") or 0)
    if ignored_previous:
        st.caption(
            f"{ignored_previous} XML(s) sobressalente(s) da última carga foram "
            "ignorados automaticamente."
        )

    xml_files = st.file_uploader(
        "Selecione os XMLs das NFs pendentes",
        type=["xml"],
        accept_multiple_files=True,
        key="pending_xml_link_files",
    )

    if not st.button(
        "VINCULAR XMLs ÀS PRÉ-NOTAS",
        type="primary",
        use_container_width=True,
        disabled=not bool(xml_files),
        key="link_pending_xmls",
    ):
        return

    groups = {}
    rejected = []
    ignored_xmls = 0
    file_store = dict(st.session_state.get("prefilter_files") or {})

    progress = st.progress(0, text="Vinculando XMLs...")
    for idx, xml_file in enumerate(xml_files, start=1):
        file_id = uuid.uuid4().hex[:16]
        raw = xml_file.getvalue()
        file_store[file_id] = {
            "name": xml_file.name,
            "ext": ".xml",
            "raw": raw,
        }

        try:
            xml_data = extract_nfe_processing_data(raw)
            identity = _xml_prefilter_identity(xml_data)
            match = match_document_to_pre_note(
                identity,
                pre_notes=pending_base,
            )

            if not match.get("matched"):
                nf_doc = normalized_nf(xml_data.get("numero_nf"))
                nf_candidates = pending_base[
                    pending_base["numero_nf"].map(normalized_nf).eq(nf_doc)
                ].copy()

                if nf_candidates.empty:
                    # A base define o universo de trabalho. XML cujo número de NF
                    # não existe na base é sobressalente e não gera tratativa.
                    ignored_xmls += 1
                    file_store.pop(file_id, None)
                else:
                    # O número da NF pertence ao universo válido; portanto este
                    # XML não pode ser descartado silenciosamente.
                    rejected.append({
                        "file_id": file_id,
                        "arquivo": xml_file.name,
                        "tipo": "XML",
                        "vinculado_base": True,
                        "nf": nf_doc,
                        "fornecedor": str(
                            xml_data.get("fornecedor_lido") or ""
                        ),
                        "motivo": str(
                            match.get("situacao")
                            or "XML NÃO VINCULADO À NF DA BASE"
                        ),
                        "aderencia_fornecedor": int(
                            match.get("score_fornecedor") or 0
                        ),
                    })
            else:
                pre_row = match["row"]
                group_key = pending_document_group_key(pre_row)
                group = groups.setdefault(
                    group_key,
                    {
                        "pre": pre_row,
                        "xmls": [],
                        "pdfs": [],
                    },
                )
                group["xmls"].append({
                    "file_id": file_id,
                    "name": xml_file.name,
                    "raw": raw,
                    "data": xml_data,
                    "score": int(
                        match.get("score_fornecedor") or 0
                    ),
                })
        except Exception:
            # Sem identificação segura não existe vínculo com a base; portanto
            # o arquivo é desconsiderado e não ocupa a fila de tratativas.
            ignored_xmls += 1
            file_store.pop(file_id, None)

        progress.progress(
            idx / max(1, len(xml_files)),
            text=f"Vinculando {idx}/{len(xml_files)} — {xml_file.name}",
        )

    progress.empty()

    # Uma única versão de XML por Pré-nota. Repetições são sobressalentes:
    # usa a melhor correspondência e descarta as demais sem gerar pendência.
    for group in groups.values():
        if len(group["xmls"]) > 1:
            group["xmls"].sort(
                key=lambda item: item.get("score", 0),
                reverse=True,
            )
            duplicates = group["xmls"][1:]
            ignored_xmls += len(duplicates)
            for duplicate in duplicates:
                file_store.pop(str(duplicate.get("file_id") or ""), None)
            group["xmls"] = group["xmls"][:1]

    rows = []
    stored_docs = {}
    for group in groups.values():
        try:
            row, stored = _build_hybrid_nf_document(group)
            rows.append(row)
            stored_docs[row["file_id"]] = stored
        except Exception as exc:
            source = (group.get("xmls") or [{}])[0]
            rejected.append({
                "file_id": str(source.get("file_id") or ""),
                "arquivo": str(source.get("name") or "XML"),
                "tipo": "PROCESSAMENTO",
                "vinculado_base": True,
                "nf": normalized_nf(
                    group["pre"].get("numero_nf")
                ),
                "fornecedor": pre_supplier_name(group["pre"]),
                "motivo": f"Falha ao preparar NF: {exc}",
                "aderencia_fornecedor": 0,
            })

    new_frame = pd.DataFrame(rows)
    if not new_frame.empty:
        new_frame["vencimento"] = new_frame["vencimento"].map(
            parse_operational_due_date
        )
        new_frame = apply_cross_checks(new_frame)
        new_frame = recalc(new_frame)

        current = st.session_state.analysis.copy()
        combined = (
            pd.concat([current, new_frame], ignore_index=True, sort=False)
            if isinstance(current, pd.DataFrame) and not current.empty
            else new_frame
        )
        dedupe_cols = [
            col for col in [
                "pre_nota_data",
                "numero_nf",
                "pre_nota_fornecedor",
            ]
            if col in combined.columns
        ]
        if dedupe_cols:
            combined = combined.drop_duplicates(
                dedupe_cols,
                keep="last",
            ).reset_index(drop=True)

        st.session_state.analysis = combined

    st.session_state.pdfs.update(stored_docs)
    st.session_state.prefilter_files = file_store
    st.session_state.prefilter_rejected = (
        list(st.session_state.get("prefilter_rejected") or [])
        + rejected
    )
    st.session_state.prefilter_stats = {
        "xml_enviados": len(xml_files),
        "notas_correspondentes": len(new_frame),
        "ignorados": ignored_xmls,
        "erros_vinculados": len(rejected),
    }

    st.session_state.pop("pending_xml_link_files", None)
    st.rerun()


def render_cte_linking_stage() -> None:
    st.markdown("### CT-e")
    st.caption(
        "Adicione os XMLs de CT-e depois que as NF-e já estiverem vinculadas. "
        "Somente CT-es que referenciem NFs do lote válido entram no fluxo; "
        "arquivos sobressalentes são ignorados automaticamente."
    )

    analysis = st.session_state.get("analysis")
    if not isinstance(analysis, pd.DataFrame) or analysis.empty:
        st.info("Vincule primeiro os XMLs das NF-e antes de adicionar CT-e.")
        return

    cte_files = st.file_uploader(
        "XMLs de CT-e",
        type=["xml"],
        accept_multiple_files=True,
        key="pending_cte_xml_files",
    )

    if st.button(
        "VINCULAR CT-e E GERAR DACTEs",
        type="primary",
        use_container_width=True,
        disabled=not bool(cte_files),
        key="link_cte_and_generate_dacte",
    ):
        links = list(st.session_state.get("cte_links") or [])
        existing_keys = {
            str(item.get("chave_cte") or "")
            for item in links
            if str(item.get("chave_cte") or "")
        }
        rejected = []
        generated = {}
        ignored_ctes = 0

        for cte_file in cte_files:
            raw = cte_file.getvalue()

            # Se o XML nem sequer puder ser identificado como CT-e, ele não faz
            # parte do universo definido pela base e é descartado silenciosamente.
            try:
                meta = extract_cte_metadata(raw)
            except Exception:
                ignored_ctes += 1
                continue

            if not is_setta_party(
                meta.tomador_nome,
                meta.cnpj_tomador,
            ):
                ignored_ctes += 1
                continue

            if meta.chave and meta.chave in existing_keys:
                ignored_ctes += 1
                continue

            refs = [digits_only(value) for value in (meta.refs_nfe or [])]
            refs = [value for value in refs if len(value) == 44]
            if not refs:
                ignored_ctes += 1
                continue

            linked_rows = []

            for ref_key in refs:
                row_match = pd.DataFrame()

                # Primeiro tenta a chave exata da NF-e.
                if "chave_nfe" in analysis.columns:
                    key_series = (
                        analysis["chave_nfe"]
                        .fillna("")
                        .astype(str)
                        .map(digits_only)
                    )
                    row_match = analysis[key_series.eq(ref_key)].copy()

                # Compatibilidade para documentos em que a chave completa não
                # esteja disponível no DataFrame: NF + CNPJ do emitente.
                if row_match.empty:
                    nf_number = ""
                    supplier_cnpj = ""
                    if len(ref_key) == 44:
                        raw_nf = ref_key[25:34]
                        nf_number = (
                            str(int(raw_nf))
                            if raw_nf.isdigit()
                            else raw_nf
                        )
                        supplier_cnpj = ref_key[6:20]

                    candidates = analysis[
                        analysis.get(
                            "numero_nf",
                            pd.Series("", index=analysis.index),
                        )
                        .fillna("")
                        .astype(str)
                        .map(normalized_nf)
                        .eq(normalized_nf(nf_number))
                    ].copy()

                    if (
                        not candidates.empty
                        and supplier_cnpj
                        and "cnpj_fornecedor" in candidates.columns
                    ):
                        cnpj_series = (
                            candidates["cnpj_fornecedor"]
                            .fillna("")
                            .astype(str)
                            .map(digits_only)
                        )
                        exact_supplier = candidates[
                            cnpj_series.eq(supplier_cnpj)
                        ].copy()
                        if not exact_supplier.empty:
                            candidates = exact_supplier

                    if len(candidates) == 1:
                        row_match = candidates

                if len(row_match) == 1:
                    linked_rows.append(row_match.iloc[0].to_dict())
                # Referências a NFs fora do lote são simplesmente ignoradas.

            unique_rows = {}
            for row in linked_rows:
                row_id = str(row.get("file_id") or "")
                if row_id:
                    unique_rows[row_id] = row
            linked_rows = list(unique_rows.values())

            # CT-e totalmente fora do universo da carga: sobressalente.
            if not linked_rows:
                ignored_ctes += 1
                continue

            # A partir daqui o CT-e pertence ao lote. Qualquer erro real passa
            # a ser tratado porque afeta uma NF válida da base.
            try:
                if meta.status_codigo and meta.status_codigo != "100":
                    raise ValueError(
                        f"CT-e {meta.numero} não autorizado: "
                        f"{meta.status_codigo} - {meta.status_motivo}"
                    )

                dacte_bytes = generate_dacte_pdf(raw)
                nf_numbers = [
                    normalized_nf(row.get("numero_nf"))
                    for row in linked_rows
                    if normalized_nf(row.get("numero_nf"))
                ]
                suppliers = {
                    str(row.get("fornecedor_padrao") or "").strip()
                    for row in linked_rows
                    if str(row.get("fornecedor_padrao") or "").strip()
                }
                supplier_name = (
                    next(iter(suppliers))
                    if len(suppliers) == 1
                    else "MULTIPLOS FORNECEDORES"
                )
                final_name = cte_output_name(
                    meta,
                    [
                        normalized_nf(digits_only(key)[25:34])
                        for key in meta.refs_nfe
                        if len(digits_only(key)) == 44
                    ],
                    supplier_name,
                )

                cte_id = uuid.uuid4().hex[:16]
                item = {
                    "cte_id": cte_id,
                    "chave_cte": meta.chave,
                    "numero_cte": meta.numero,
                    "serie_cte": meta.serie,
                    "transportadora": meta.emitente,
                    "cnpj_transportadora": meta.cnpj_emitente,
                    "tomador_servico": meta.tomador_nome,
                    "cnpj_tomador": meta.cnpj_tomador,
                    "arquivo_original": cte_file.name,
                    "arquivo_final": final_name,
                    "bytes": dacte_bytes,
                    "linked_file_ids": [
                        str(row.get("file_id") or "")
                        for row in linked_rows
                        if str(row.get("file_id") or "")
                    ],
                    "linked_nf_numbers": nf_numbers,
                    "fornecedor_vinculado": supplier_name,
                    "refs_nfe": refs,
                }
                links.append(item)
                existing_keys.add(meta.chave)
                generated[cte_id] = item

            except Exception as exc:
                rejected.append({
                    "arquivo": cte_file.name,
                    "tipo": "CT-e",
                    "motivo": str(exc),
                })

        st.session_state.cte_links = links
        st.session_state.cte_outputs.update(generated)
        st.session_state.cte_rejected = rejected
        st.session_state.cte_ignored_count = ignored_ctes
        st.session_state.pop("pending_cte_xml_files", None)
        st.rerun()

    links = list(st.session_state.get("cte_links") or [])
    rejected = list(st.session_state.get("cte_rejected") or [])
    ignored_ctes = int(st.session_state.get("cte_ignored_count") or 0)

    if links:
        view = pd.DataFrame([
            {
                "CT-e": item.get("numero_cte"),
                "Transportadora": item.get("transportadora"),
                "NFs vinculadas": ", ".join(item.get("linked_nf_numbers") or []),
                "Arquivo": item.get("arquivo_final"),
            }
            for item in links
        ])
        st.success(f"{len(links)} CT-e(s) vinculado(s) e DACTE(s) gerado(s).")
        _setta_dataframe(
            view,
            use_container_width=True,
            hide_index=True,
        )

        dacte_buffer = io.BytesIO()
        with zipfile.ZipFile(
            dacte_buffer,
            "w",
            compression=zipfile.ZIP_DEFLATED,
        ) as dacte_zip:
            for item in links:
                source_name = str(item.get("arquivo_final") or "").strip()
                linked_analysis = st.session_state.get("analysis")
                preview_rows = (
                    linked_analysis.to_dict("records")
                    if isinstance(linked_analysis, pd.DataFrame)
                    and not linked_analysis.empty else []
                )
                supplier_name = (
                    cte_supplier_from_rows(item, preview_rows)
                    or str(item.get("fornecedor_vinculado") or "").strip()
                )
                name = (
                    cte_zip_safe_name(
                        source_name,
                        str(item.get("numero_cte") or ""),
                        str(item.get("transportadora") or ""),
                        list(item.get("linked_nf_numbers") or []),
                        str(item.get("chave_cte") or ""),
                        supplier_name,
                    )
                    if source_name else ""
                )
                payload = item.get("bytes")
                if name and payload:
                    dacte_zip.writestr(name, payload)

        st.download_button(
            "BAIXAR DACTEs PARA CONFERÊNCIA",
            dacte_buffer.getvalue(),
            file_name=f"DACTEs_{now_local():%Y%m%d_%H%M%S}.zip",
            mime="application/zip",
            use_container_width=True,
            key="download_dactes_preview",
                on_click="ignore",
        )

    if ignored_ctes:
        st.caption(
            f"{ignored_ctes} CT-e(s) sobressalente(s) foram ignorados automaticamente."
        )

    if rejected:
        st.error(
            f"{len(rejected)} CT-e(s) vinculados ao lote precisam de atenção antes da geração final."
        )
        _setta_dataframe(
            pd.DataFrame(rejected),
            use_container_width=True,
            hide_index=True,
            column_config={
                "arquivo": st.column_config.TextColumn("Arquivo", width="large"),
                "tipo": "Tipo",
                "motivo": st.column_config.TextColumn(
                    "Motivo",
                    width="large",
                ),
            },
        )


def _pdf_document_keys(text: str) -> list[str]:
    """Extrai chaves fiscais de 44 dígitos preservando NF-e (55) e CT-e (57)."""
    keys = []
    seen = set()
    patterns = [
        r"(?<!\d)(?:\d[\s\.\-]*){44}(?!\d)",
        r"\b\d{44}\b",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, str(text or "")):
            key = digits_only(match.group(0))
            if len(key) == 44 and key not in seen:
                seen.add(key)
                keys.append(key)
    return keys


def _analysis_rows_for_nfe_keys(
    analysis: pd.DataFrame,
    nfe_keys: list[str],
) -> list[dict]:
    if not isinstance(analysis, pd.DataFrame) or analysis.empty:
        return []

    linked = {}
    key_series = (
        analysis.get("chave_nfe", pd.Series("", index=analysis.index))
        .fillna("")
        .astype(str)
        .map(digits_only)
    )
    number_series = (
        analysis.get("numero_nf", pd.Series("", index=analysis.index))
        .fillna("")
        .astype(str)
        .map(normalized_nf)
    )
    cnpj_series = (
        analysis.get("cnpj_fornecedor", pd.Series("", index=analysis.index))
        .fillna("")
        .astype(str)
        .map(digits_only)
    )

    for ref_key in nfe_keys:
        ref = digits_only(ref_key)
        if len(ref) != 44 or ref[20:22] != "55":
            continue

        hit = analysis[key_series.eq(ref)].copy()
        if hit.empty:
            raw_nf = ref[25:34]
            nf = str(int(raw_nf)) if raw_nf.isdigit() else raw_nf
            supplier_cnpj = ref[6:20]
            # A ausência de uma chave correspondente não autoriza vincular
            # pelo número isolado. Exigir CNPJ IDÊNTICO e NF sem chave
            # previamente identificada (PDF sem XML), sem ambiguidade.
            candidates = analysis[
                number_series.eq(normalized_nf(nf))
                & cnpj_series.eq(supplier_cnpj)
                & key_series.eq("")
            ].copy()
            if len(candidates) == 1:
                hit = candidates

        if len(hit) == 1:
            row = hit.iloc[0].to_dict()
            row_id = str(row.get("file_id") or "")
            if row_id:
                linked[row_id] = row

    return list(linked.values())


def _analysis_rows_for_cte_pdf(
    analysis: pd.DataFrame,
    text: str,
) -> list[dict]:
    keys = _pdf_document_keys(text)
    nfe_keys = [key for key in keys if key[20:22] == "55"]
    linked = _analysis_rows_for_nfe_keys(analysis, nfe_keys)
    if linked:
        return linked

    # Fallback somente quando o DACTE não expõe a chave da NF-e como texto.
    # Usa números explicitamente identificados como NF no documento.
    normalized = normalize_text(text)
    nf_numbers = {
        normalized_nf(value)
        for value in re.findall(
            r"\bNF(?:-E)?\s*(?:N[Oº°\.]?\s*)?0*(\d{1,9})\b",
            normalized,
            flags=re.IGNORECASE,
        )
        if normalized_nf(value)
    }
    if not nf_numbers:
        return []

    rows = {}
    series = (
        analysis.get("numero_nf", pd.Series("", index=analysis.index))
        .fillna("")
        .astype(str)
        .map(normalized_nf)
    )
    for nf in nf_numbers:
        hit = analysis[series.eq(nf)].copy()
        if len(hit) == 1:
            row = hit.iloc[0].to_dict()
            row_id = str(row.get("file_id") or "")
            if row_id:
                rows[row_id] = row
    return list(rows.values())


def _start_stage2_document_search(pending_base: pd.DataFrame, requested: bool) -> bool:
    """Executa a busca remota SOMENTE após clique explícito na etapa 2.

    A transição da etapa 1 não chama biblioteca, não baixa XMLs e não
    reprocessa documentos. Resultados anteriores continuam em sessão.
    """
    if not requested or pending_base.empty:
        return False
    st.session_state.nf_stage2_search_started = True
    # Um novo clique é uma reconsulta explícita, inclusive após erro.
    st.session_state.pop("nf_xml_auto_signature", None)
    nf_xml_library.prefill_stage2(pending_base)
    if st.session_state.get("document_upload_cache"):
        # Um documento novo pode ter surgido desde a última conferência.
        st.session_state.document_reprocess_needed = True
    return True


def render_document_linking_stage() -> None:
    section_band(
        "02 · VALIDAÇÃO",
        "DOCUMENTOS FISCAIS",
        "XML / PDF · VINCULAÇÃO E CONFERÊNCIA AUTOMÁTICA",
    )

    if not st.session_state.get("base_analysis_ready"):
        if (
            st.session_state.get("pre_notes_db_loaded")
            and st.session_state.get("mrp_db_loaded")
        ):
            _refresh_missing_mrp_analysis()
            st.session_state.base_analysis_ready = True
            st.session_state.base_analysis_at = now_local().isoformat(
                timespec="seconds"
            )
        else:
            st.warning(
                "As bases necessárias ainda não estão disponíveis nesta sessão. "
                "Volte às pré-notas ou use CONFIGURAÇÕES > ACOMPANHAMENTO DE API "
                "para atualizar as fontes."
            )
            return

    pending_base = selected_pending_pre_notes()
    if pending_base.empty:
        st.warning(
            "Nenhuma NF foi selecionada na etapa anterior. Volte à base e "
            "selecione as NFs que devem receber documentos."
        )
        return

    st.caption(
        f"LOTE SELECIONADO · {len(pending_base)} NF(s) · "
        "DOCUMENTOS PRINCIPAIS: BIBLIOTECA XML"
    )
    start_search = st.button(
        (
            "RECONSULTAR DOCUMENTOS NO BANCO"
            if st.session_state.get("nf_stage2_search_started")
            else "INICIAR BUSCA DE DOCUMENTOS"
        ),
        type="primary",
        use_container_width=True,
        key="nf_stage2_start_search",
    )
    # Upload é contingência: disponível, porém fora do fluxo principal.
    with st.expander("UPLOAD MANUAL DE XML/PDF · CONTINGÊNCIA", expanded=False):
        st.caption(
            "Utilize somente quando o documento não estiver na biblioteca. "
            "O upload não altera a base de NFs selecionadas."
        )
        uploaded = st.file_uploader(
            "XMLs e PDFs de NF-e / CT-e",
            type=["xml", "pdf"],
            accept_multiple_files=True,
            key="pending_fiscal_documents",
        )

    live_documents = []
    if uploaded:
        live_documents = [
            {
                "name": file.name,
                "raw": file.getvalue(),
                "ext": Path(file.name).suffix.lower(),
            }
            for file in uploaded
        ]

    cached_documents = list(st.session_state.get("document_upload_cache") or [])
    if live_documents:
        # Upload manual complementa a biblioteca, sem apagar os XMLs pré-carregados.
        import hashlib as _xml_hashlib
        fingerprints={
            _xml_hashlib.sha256(item.get("raw") or b"").hexdigest()
            for item in cached_documents
        }
        for item in live_documents:
            digest=_xml_hashlib.sha256(item["raw"]).hexdigest()
            if digest not in fingerprints:
                cached_documents.append(item)
                fingerprints.add(digest)
        st.session_state.document_upload_cache = cached_documents

    # Todos os controles da etapa 2 já foram desenhados antes do acesso ao
    # banco. A biblioteca jamais é consultada na abertura automática da etapa.
    if start_search:
        with st.spinner("BUSCANDO E CONFERINDO DOCUMENTOS DO LOTE..."):
            _start_stage2_document_search(pending_base, requested=True)
    cached_documents = list(st.session_state.get("document_upload_cache") or [])
    if not st.session_state.get("nf_stage2_search_started") and not cached_documents:
        st.info(
            "ETAPA 2 PRONTA. Clique em INICIAR BUSCA DE DOCUMENTOS para "
            "localizar os XMLs da seleção. O upload manual permanece como contingência."
        )
    elif st.session_state.get("nf_stage2_search_started"):
        _library_stats = st.session_state.get("nf_xml_auto_stats") or {}
        if _library_stats:
            st.caption(
                f"ÚLTIMA CONSULTA · {_library_stats.get('nfe', 0)} NF-e · "
                f"{_library_stats.get('cte', 0)} CT-e · "
                f"{_library_stats.get('missing', 0)} NF(s) não encontrada(s)"
            )
            if _library_stats.get("pending_name"):
                st.warning(
                    f"{_library_stats['pending_name']} NF(s) com emitente "
                    "não confirmado. Consulte ou faça conferência manual."
                )
            if _library_stats.get("download_errors"):
                st.warning(
                    f"{_library_stats['download_errors']} falha(s) de consulta/download. "
                    "Clique em RECONSULTAR DOCUMENTOS NO BANCO para tentar novamente."
                )

    documents_to_process = cached_documents
    # O botão VALIDAR só será liberado depois da análise deste lote.
    import hashlib
    _doc_fingerprint = hashlib.sha256()
    for _document in sorted(documents_to_process, key=lambda item: str(item.get("name") or "")):
        _doc_fingerprint.update(str(_document.get("name") or "").encode("utf-8"))
        _doc_fingerprint.update(hashlib.sha256(_document.get("raw") or b"").digest())
    current_signature = (
        _doc_fingerprint.hexdigest() if documents_to_process else ""
    )
    st.session_state.nf_documents_current_signature = current_signature

    if cached_documents:
        class _CachedFiscalUpload:
            def __init__(self, item):
                self.name = str(item.get("name") or "documento")
                self._content = item.get("raw") or b""

            def getvalue(self):
                return self._content

        uploaded = [
            _CachedFiscalUpload(item)
            for item in cached_documents
        ]

    process_documents = False
    if documents_to_process:
        # Contingência: a busca automática já analisa os XMLs recuperados.
        # Só exibir reanálise manual quando existirem documentos carregados.
        process_documents = st.button(
            "REANALISAR DOCUMENTOS CARREGADOS",
            type="secondary",
            use_container_width=True,
            key="process_fiscal_documents",
        )
    auto_reprocess = bool(
        documents_to_process
        and st.session_state.get("document_reprocess_needed")
    )

    if process_documents or auto_reprocess:
        st.session_state.document_reprocess_needed = False
        nf_candidates = []
        cte_candidates = []
        ignored = 0
        ignored_items = []
        nf_rejected = []
        cte_rejected = []
        cte_non_setta = []
        groups = {}
        file_store = dict(st.session_state.get("prefilter_files") or {})

        progress = st.progress(0, text="Classificando documentos...")

        for idx, file in enumerate(uploaded, start=1):
            raw = file.getvalue()
            ext = Path(file.name).suffix.lower()
            file_id = uuid.uuid4().hex[:16]

            if ext == ".xml":
                # CT-e primeiro: o parser valida explicitamente a raiz do modelo 57.
                try:
                    meta = extract_cte_metadata(raw)
                    cte_candidates.append({
                        "file_id": file_id,
                        "name": file.name,
                        "ext": ext,
                        "raw": raw,
                        "source": "XML",
                        "meta": meta,
                        "tomador_servico": meta.tomador_nome,
                        "cnpj_tomador": meta.cnpj_tomador,
                    })
                    progress.progress(
                        idx / max(1, len(uploaded)),
                        text=f"Classificando {idx}/{len(uploaded)} — {file.name}",
                    )
                    continue
                except Exception:
                    pass

                try:
                    xml_data = extract_nfe_processing_data(raw)
                    nf_candidates.append({
                        "file_id": file_id,
                        "name": file.name,
                        "ext": ext,
                        "raw": raw,
                        "source": "XML",
                        "data": xml_data,
                    })
                except Exception:
                    ignored += 1
                    ignored_items.append({
                        "arquivo": file.name,
                        "tipo": "XML",
                        "motivo": "Arquivo não identificado como NF-e ou CT-e válido.",
                    })

            elif ext == ".pdf":
                try:
                    text, reading_method = extract_pdf_text(
                        raw,
                        ocr_fallback=False,
                    )
                except Exception:
                    ignored += 1
                    ignored_items.append({
                        "arquivo": file.name,
                        "tipo": "PDF",
                        "motivo": "PDF sem leitura suficiente para identificar NF-e/CT-e.",
                    })
                    progress.progress(
                        idx / max(1, len(uploaded)),
                        text=f"Classificando {idx}/{len(uploaded)} — {file.name}",
                    )
                    continue

                normalized = normalize_text(text)
                is_cte = (
                    "DACTE" in normalized
                    or "CONHECIMENTO DE TRANSPORTE ELETRONICO" in normalized
                )
                if is_cte:
                    tomador_scope = cte_pdf_tomador_scope(text)
                    cnpj_tomador_pdf = ""
                    cnpj_match = re.search(
                        r"\b\d{2}[\. ]?\d{3}[\. ]?\d{3}[/ ]?\d{4}[- ]?\d{2}\b",
                        tomador_scope,
                    )
                    if cnpj_match:
                        cnpj_tomador_pdf = digits_only(
                            cnpj_match.group(0)
                        )
                    cte_candidates.append({
                        "file_id": file_id,
                        "name": file.name,
                        "ext": ext,
                        "raw": raw,
                        "source": "PDF",
                        "text": text,
                        "reading_method": reading_method,
                        "tomador_servico": tomador_scope[:220],
                        "cnpj_tomador": cnpj_tomador_pdf,
                    })
                else:
                    nf_candidates.append({
                        "file_id": file_id,
                        "name": file.name,
                        "ext": ext,
                        "raw": raw,
                        "source": "PDF",
                    })
            else:
                ignored += 1
                ignored_items.append({
                    "arquivo": file.name,
                    "tipo": ext or "ARQUIVO",
                    "motivo": "Formato não suportado nesta etapa.",
                })

            progress.progress(
                idx / max(1, len(uploaded)),
                text=f"Classificando {idx}/{len(uploaded)} — {file.name}",
            )

        # 1) NF-e primeiro, pois os CT-es dependem das NF-e já vinculadas.
        for item in nf_candidates:
            file_id = item["file_id"]
            file_store[file_id] = {
                "name": item["name"],
                "ext": item["ext"],
                "raw": item["raw"],
            }

            if item["source"] == "XML":
                xml_data = item["data"]
                identity = _xml_prefilter_identity(xml_data)
                match = match_document_to_pre_note(
                    identity,
                    pre_notes=pending_base,
                )
                nf_doc = normalized_nf(xml_data.get("numero_nf"))

                if not match.get("matched"):
                    nf_hits = pending_base[
                        pending_base["numero_nf"].map(normalized_nf).eq(nf_doc)
                    ].copy() if nf_doc else pd.DataFrame()
                    nf_rejected.append({
                        "file_id": file_id,
                        "arquivo": item["name"],
                        "tipo": "NF-e XML",
                        "vinculado_base": not nf_hits.empty,
                        "nf": nf_doc,
                        "fornecedor": str(
                            xml_data.get("fornecedor_lido") or ""
                        ),
                        "motivo": str(
                            match.get("situacao")
                            or (
                                "NF NÃO LOCALIZADA AUTOMATICAMENTE NA BASE. "
                                "SELECIONE A PRÉ-NOTA PARA VINCULAR MANUALMENTE."
                            )
                        ),
                        "aderencia_fornecedor": int(
                            match.get("score_fornecedor") or 0
                        ),
                    })
                    continue

                pre_row = match["row"]
                key = pending_document_group_key(pre_row)
                group = groups.setdefault(
                    key,
                    {"pre": pre_row, "xmls": [], "pdfs": []},
                )
                group["xmls"].append({
                    "file_id": file_id,
                    "name": item["name"],
                    "raw": item["raw"],
                    "data": xml_data,
                    "score": int(match.get("score_fornecedor") or 0),
                })
                continue

            # NF-e em PDF.
            identity = inspect_nf_pdf_identity(
                item["name"],
                item["raw"],
                st.session_state.suppliers,
            )
            match = match_document_to_pre_note(
                identity,
                pre_notes=pending_base,
            )
            nf_doc = normalized_nf(identity.get("numero_nf"))

            if not match.get("matched"):
                nf_hits = pending_base[
                    pending_base["numero_nf"].map(normalized_nf).eq(nf_doc)
                ].copy() if nf_doc else pd.DataFrame()
                nf_rejected.append({
                    "file_id": file_id,
                    "arquivo": item["name"],
                    "tipo": "NF-e PDF",
                    "vinculado_base": not nf_hits.empty,
                    "nf": nf_doc,
                    "fornecedor": str(
                        identity.get("fornecedor_lido")
                        or identity.get("fornecedor_padrao")
                        or ""
                    ),
                    "motivo": str(
                        match.get("situacao")
                        or (
                            "NF NÃO LOCALIZADA AUTOMATICAMENTE NA BASE. "
                            "SELECIONE A PRÉ-NOTA PARA VINCULAR MANUALMENTE."
                        )
                    ),
                    "aderencia_fornecedor": int(
                        match.get("score_fornecedor") or 0
                    ),
                })
                continue

            pre_row = match["row"]
            key = pending_document_group_key(pre_row)
            group = groups.setdefault(
                key,
                {"pre": pre_row, "xmls": [], "pdfs": []},
            )
            group["pdfs"].append({
                "file_id": file_id,
                "name": item["name"],
                "raw": item["raw"],
                "identity": identity,
                "score": int(match.get("score_fornecedor") or 0),
            })

        # Mantém somente uma versão por tipo para cada NF.
        for group in groups.values():
            for doc_type in ("xmls", "pdfs"):
                docs = group[doc_type]
                if len(docs) > 1:
                    docs.sort(
                        key=lambda value: value.get("score", 0),
                        reverse=True,
                    )
                    extras = docs[1:]
                    ignored += len(extras)
                    for extra in extras:
                        ignored_items.append({
                            "arquivo": str(extra.get("name") or "Documento"),
                            "tipo": "NF-e duplicada",
                            "motivo": (
                                "Versão sobressalente da mesma NF; foi mantido "
                                "o documento com melhor correspondência."
                            ),
                        })
                        file_store.pop(
                            str(extra.get("file_id") or ""),
                            None,
                        )
                    group[doc_type] = docs[:1]

        rows = []
        stored_docs = {}
        for group in groups.values():
            try:
                row, stored = _build_hybrid_nf_document(group)
                rows.append(row)
                stored_docs[row["file_id"]] = stored
            except Exception as exc:
                source = (
                    (group.get("xmls") or group.get("pdfs") or [{}])[0]
                )
                nf_rejected.append({
                    "file_id": str(source.get("file_id") or ""),
                    "arquivo": str(source.get("name") or "Documento"),
                    "tipo": "PROCESSAMENTO NF-e",
                    "vinculado_base": True,
                    "nf": normalized_nf(
                        group["pre"].get("numero_nf")
                    ),
                    "fornecedor": pre_supplier_name(group["pre"]),
                    "motivo": f"Falha ao preparar NF: {exc}",
                    "aderencia_fornecedor": 0,
                })

        new_frame = pd.DataFrame(rows)
        if not new_frame.empty:
            new_frame["vencimento"] = new_frame["vencimento"].map(
                parse_operational_due_date
            )
            new_frame = apply_cross_checks(new_frame)
            new_frame = recalc(new_frame)

            current = st.session_state.analysis.copy()
            combined = (
                pd.concat(
                    [current, new_frame],
                    ignore_index=True,
                    sort=False,
                )
                if isinstance(current, pd.DataFrame) and not current.empty
                else new_frame
            )
            dedupe_cols = [
                col
                for col in [
                    "pre_nota_data",
                    "numero_nf",
                    "pre_nota_fornecedor",
                ]
                if col in combined.columns
            ]
            if dedupe_cols:
                combined = combined.drop_duplicates(
                    dedupe_cols,
                    keep="last",
                ).reset_index(drop=True)
            st.session_state.analysis = combined

        st.session_state.pdfs.update(stored_docs)
        st.session_state.prefilter_files = file_store

        # 2) CT-e depois que o lote de NF-e já está atualizado.
        analysis = st.session_state.analysis.copy()
        links = list(st.session_state.get("cte_links") or [])
        existing_cte_keys = {
            str(item.get("chave_cte") or "")
            for item in links
            if str(item.get("chave_cte") or "")
        }

        for item in cte_candidates:
            if not isinstance(analysis, pd.DataFrame) or analysis.empty:
                ignored += 1
                ignored_items.append({
                    "arquivo": item.get("name") or "CT-e",
                    "tipo": "CT-e",
                    "motivo": "Nenhuma NF-e vinculada estava disponível para associar o CT-e.",
                })
                continue

            linked_rows = []
            meta = item.get("meta")

            if item["source"] == "XML":
                refs = [
                    digits_only(value)
                    for value in (meta.refs_nfe or [])
                ]
                refs = [
                    value
                    for value in refs
                    if len(value) == 44 and value[20:22] == "55"
                ]
                linked_rows = _analysis_rows_for_nfe_keys(
                    analysis,
                    refs,
                )
                if not linked_rows:
                    cte_rejected.append({
                        "arquivo": item["name"],
                        "tipo": "CT-e XML",
                        "motivo": (
                            f"CT-e {meta.numero or ''} não encontrou nenhuma das "
                            "NF-e referenciadas entre as NFs vinculadas desta carga."
                        ),
                    })
                    continue

                if not cte_tomador_confirmed_setta(
                    meta.tomador_nome,
                    meta.cnpj_tomador,
                    linked_rows,
                ):
                    cte_non_setta.append({
                        "arquivo": item["name"],
                        "cte": meta.numero,
                        "tomador": (
                            meta.tomador_nome
                            or "NÃO IDENTIFICADO COMO SETTA"
                        ),
                        "cnpj_tomador": meta.cnpj_tomador,
                        "chave_cte": meta.chave,
                    })
                    continue

                try:
                    if meta.status_codigo and meta.status_codigo != "100":
                        raise ValueError(
                            f"CT-e {meta.numero} não autorizado: "
                            f"{meta.status_codigo} - {meta.status_motivo}"
                        )

                    if meta.chave and meta.chave in existing_cte_keys:
                        ignored += 1
                        ignored_items.append({
                            "arquivo": item.get("name") or "CT-e XML",
                            "tipo": "CT-e duplicado",
                            "motivo": f"Chave do CT-e {meta.numero or ''} já vinculada ao lote.",
                        })
                        continue

                    payload = generate_dacte_pdf(item["raw"])
                    nf_numbers = [
                        normalized_nf(row.get("numero_nf"))
                        for row in linked_rows
                        if normalized_nf(row.get("numero_nf"))
                    ]
                    suppliers = {
                        str(row.get("fornecedor_padrao") or "").strip()
                        for row in linked_rows
                        if str(row.get("fornecedor_padrao") or "").strip()
                    }
                    supplier_name = (
                        next(iter(suppliers))
                        if len(suppliers) == 1
                        else "MULTIPLOS FORNECEDORES"
                    )
                    final_name = cte_output_name(
                        meta,
                        [
                            normalized_nf(digits_only(key)[25:34])
                            for key in meta.refs_nfe
                            if len(digits_only(key)) == 44
                        ],
                        supplier_name,
                    )
                    chave_cte = meta.chave
                    numero_cte = meta.numero
                    transportadora = meta.emitente
                    cnpj_transportadora = meta.cnpj_emitente
                    refs_nfe = refs
                except Exception as exc:
                    cte_rejected.append({
                        "arquivo": item["name"],
                        "tipo": "CT-e XML",
                        "motivo": str(exc),
                    })
                    continue

            else:
                text = str(item.get("text") or "")
                linked_rows = _analysis_rows_for_cte_pdf(
                    analysis,
                    text,
                )
                if not linked_rows:
                    cte_rejected.append({
                        "arquivo": item["name"],
                        "tipo": "CT-e PDF",
                        "motivo": (
                            "DACTE identificado, mas nenhuma NF-e referenciada "
                            "foi localizada entre as NFs vinculadas desta carga."
                        ),
                    })
                    continue

                tomador_scope = cte_pdf_tomador_scope(text)
                if not cte_tomador_confirmed_setta(
                    item.get("tomador_servico"),
                    item.get("cnpj_tomador"),
                    linked_rows,
                    tomador_scope,
                ):
                    cte_non_setta.append({
                        "arquivo": item["name"],
                        "cte": "",
                        "tomador": (
                            tomador_scope[:220]
                            or "NÃO IDENTIFICADO COMO SETTA"
                        ),
                        "cnpj_tomador": str(
                            item.get("cnpj_tomador") or ""
                        ),
                    })
                    continue

                keys = _pdf_document_keys(text)
                cte_keys = [
                    key for key in keys
                    if len(key) == 44 and key[20:22] == "57"
                ]
                chave_cte = cte_keys[0] if cte_keys else ""
                if chave_cte and chave_cte in existing_cte_keys:
                    ignored += 1
                    ignored_items.append({
                        "arquivo": item.get("name") or "CT-e PDF",
                        "tipo": "CT-e duplicado",
                        "motivo": "Chave do CT-e já vinculada ao lote.",
                    })
                    continue

                numero_cte = ""
                cnpj_transportadora = ""
                if chave_cte:
                    raw_num = chave_cte[25:34]
                    numero_cte = (
                        str(int(raw_num))
                        if raw_num.isdigit()
                        else raw_num
                    )
                    cnpj_transportadora = chave_cte[6:20]
                if not numero_cte:
                    match_number = re.search(
                        r"CT-?E\s*(?:N[Oº°\.]?\s*)?0*(\d{1,9})",
                        normalize_text(text),
                        flags=re.IGNORECASE,
                    )
                    if match_number:
                        numero_cte = normalized_nf(
                            match_number.group(1)
                        )

                payload = item["raw"]
                final_name = item["name"]
                transportadora = ""
                refs_nfe = [
                    key for key in keys
                    if len(key) == 44 and key[20:22] == "55"
                ]

            nf_numbers = [
                normalized_nf(row.get("numero_nf"))
                for row in linked_rows
                if normalized_nf(row.get("numero_nf"))
            ]
            # CT-e em PDF também preserva o fornecedor das NFs comprovadas.
            linked_suppliers = {
                str(row.get("fornecedor_padrao") or "").strip()
                for row in linked_rows
                if str(row.get("fornecedor_padrao") or "").strip()
            }
            supplier_name = (
                next(iter(linked_suppliers))
                if len(linked_suppliers) == 1
                else "MULTIPLOS FORNECEDORES" if linked_suppliers else ""
            )
            cte_id = uuid.uuid4().hex[:16]
            link = {
                "cte_id": cte_id,
                "chave_cte": chave_cte,
                "numero_cte": numero_cte,
                "serie_cte": (
                    meta.serie
                    if item["source"] == "XML"
                    else ""
                ),
                "transportadora": transportadora,
                "cnpj_transportadora": cnpj_transportadora,
                "arquivo_original": item["name"],
                "arquivo_final": final_name,
                "bytes": payload,
                "linked_file_ids": [
                    str(row.get("file_id") or "")
                    for row in linked_rows
                    if str(row.get("file_id") or "")
                ],
                "linked_nf_numbers": nf_numbers,
                "fornecedor_vinculado": supplier_name,
                "refs_nfe": refs_nfe,
                "origem": item["source"],
                "tomador_servico": str(
                    item.get("tomador_servico")
                    or (
                        meta.tomador_nome
                        if item["source"] == "XML" and meta is not None
                        else ""
                    )
                    or ""
                ).strip(),
                "cnpj_tomador": str(
                    item.get("cnpj_tomador")
                    or (
                        meta.cnpj_tomador
                        if item["source"] == "XML" and meta is not None
                        else ""
                    )
                    or ""
                ).strip(),
            }
            links.append(link)
            if chave_cte:
                existing_cte_keys.add(chave_cte)

        st.session_state.cte_links = links
        st.session_state.cte_rejected = cte_rejected
        st.session_state.cte_ignored_non_setta = cte_non_setta
        st.session_state.prefilter_rejected = nf_rejected
        st.session_state.prefilter_stats = {
            "enviados": len(uploaded),
            "nf_classificados": len(nf_candidates),
            "cte_classificados": len(cte_candidates),
            "nf_vinculados": len(new_frame),
            "cte_vinculados": len(links),
            "cte_desconsiderados_tomador": len(cte_non_setta),
            "ignorados": ignored,
            "erros_nf_vinculados": len(nf_rejected),
            "erros_cte_vinculados": len(cte_rejected),
        }
        st.session_state.document_link_stats = dict(
            st.session_state.prefilter_stats
        )
        st.session_state.nf_documents_analyzed_signature = current_signature
        _unassociated = list(ignored_items)
        for _item in nf_rejected:
            if not bool(_item.get("vinculado_base")):
                _unassociated.append({
                    "arquivo": _item.get("arquivo") or "NF-e",
                    "tipo": _item.get("tipo") or "NF-e",
                    "motivo": _item.get("motivo") or "Sem associação com a base principal.",
                })
        st.session_state.document_ignored_items = _unassociated
        progress.empty()
        # O resultado já está no estado e é renderizado abaixo nesta execução.
        # Evita outra execução integral e a sobreposição branca do Streamlit.

    stats = st.session_state.get("document_link_stats") or {}
    analysis = st.session_state.get("analysis")
    cte_links = list(st.session_state.get("cte_links") or [])

    if isinstance(analysis, pd.DataFrame) and not analysis.empty:
        merged = recalc(apply_cross_checks(analysis.copy()))
        st.session_state.analysis = merged
        _batch_audit = _audit_selected_nf_batch(pending_base, merged)
        _show_nf_batch_audit(_batch_audit)
        _manual_notice = st.session_state.pop("nf_stage2_manual_notice", "")
        if _manual_notice:
            st.success(_manual_notice)

        # Uma NF sem XML continua pendente na BASE, mas o operador pode
        # retirá-la explicitamente do LOTE ATUAL para concluir as demais.
        # Não altera o Protheus, o banco, a biblioteca nem a pré-nota original.
        if _batch_audit["faltantes"]:
            with st.expander(
                f"RESOLVER NFs SEM DOCUMENTO ({len(_batch_audit['faltantes'])})",
                expanded=True,
            ):
                st.info(
                    "Para uma NF sem CNPJ identificado, informe o CNPJ do emitente "
                    "e busque seu XML na Biblioteca por NF + CNPJ. O aplicativo "
                    "confere o conteúdo fiscal antes de vinculá-lo. Caso não exista "
                    "XML, mantenha a pendência ou retire a NF somente deste lote."
                )
                _missing_options = {}
                for _, _pre in pending_base.iterrows():
                    _number = normalized_nf(_pre.get("numero_nf"))
                    _cnpj = digits_only(_pre.get("cnpj"))
                    _is_missing = any(
                        normalized_nf(item.get("NF")) == _number
                        and not (
                            len(digits_only(item.get("CNPJ"))) == 14
                            and len(_cnpj) == 14
                            and digits_only(item.get("CNPJ")) != _cnpj
                        )
                        for item in _batch_audit["faltantes"]
                    )
                    if _is_missing:
                        _key = flow_nf_key(_pre)
                        _supplier = str(_pre.get("fornecedor") or "").strip()
                        _missing_options[
                            f"NF {_number} · {_cnpj or 'CNPJ NÃO INFORMADO'}"
                            f" · {_supplier or 'FORNECEDOR NÃO INFORMADO'}"
                        ] = _key

                st.markdown("##### CONSULTAR XML PELO CNPJ DO EMITENTE")
                _chosen_label = st.selectbox(
                    "SELECIONE A NF COM PENDÊNCIA",
                    options=list(_missing_options),
                    key="nf_stage2_manual_target",
                )
                _chosen_key = _missing_options.get(_chosen_label)
                _chosen_rows = pending_base.loc[
                    pending_base.apply(flow_nf_key, axis=1).eq(_chosen_key)
                ].copy() if _chosen_key else pd.DataFrame()
                _chosen_pre = (
                    _chosen_rows.iloc[0] if len(_chosen_rows) == 1 else None
                )
                if _chosen_pre is not None:
                    _chosen_nf = normalized_nf(_chosen_pre.get("numero_nf"))
                    _current_cnpj = digits_only(_chosen_pre.get("cnpj"))
                    _form_key = hashlib.sha256(_chosen_key.encode("utf-8")).hexdigest()[:14]
                    with st.form(f"nf_stage2_manual_cnpj_search_form_{_form_key}"):
                        _manual_cnpj = st.text_input(
                            "CNPJ DO EMITENTE",
                            value=_current_cnpj,
                            placeholder="00.000.000/0000-00",
                            help=(
                                "Informe o CNPJ da empresa que emitiu a NF-e. "
                                "O campo não altera o cadastro de fornecedores."
                            ),
                        )
                        _manual_submit = st.form_submit_button(
                            "BUSCAR XML POR NF + CNPJ",
                            type="primary",
                            use_container_width=True,
                        )
                    if _manual_submit:
                        _typed_cnpj = digits_only(_manual_cnpj)
                        if not valid_cnpj(_typed_cnpj):
                            st.error("CNPJ inválido. Confira os 14 dígitos e os verificadores.")
                        elif valid_cnpj(_current_cnpj) and _current_cnpj != _typed_cnpj:
                            st.error(
                                "A NF selecionada já possui outro CNPJ válido. "
                                "A correção exige conferência da origem, sem substituição automática."
                            )
                        else:
                            try:
                                with st.spinner(
                                    f"Consultando XML da NF {_chosen_nf} e conferindo o emitente..."
                                ):
                                    _recovered = nf_xml_library.recover_nfe_by_manual_cnpj(
                                        _chosen_nf, _typed_cnpj
                                    )
                                if _recovered.get("status") == "encontrado":
                                    _manual_overrides = dict(
                                        st.session_state.get("nf_stage2_manual_cnpjs") or {}
                                    )
                                    _manual_overrides[_chosen_key] = _typed_cnpj
                                    st.session_state.nf_stage2_manual_cnpjs = _manual_overrides
                                    st.session_state.nf_stage2_search_started = True
                                    st.session_state.nf_stage2_manual_notice = (
                                        f"NF {_chosen_nf}: XML encontrado e CNPJ do "
                                        "emitente confirmado. Reanalisando o lote."
                                    )
                                    st.rerun()
                                else:
                                    st.warning(
                                        str(_recovered.get("mensagem") or
                                            "Nenhum XML seguro encontrado na biblioteca.")
                                    )
                            except Exception as exc:
                                st.error(f"Não foi possível consultar a Biblioteca XML: {exc}")
                else:
                    st.error("Não foi possível identificar uma única NF para a conferência.")

                _ignore_labels = st.multiselect(
                    "NFs QUE FICARÃO PARA O PRÓXIMO LOTE",
                    options=list(_missing_options.keys()),
                    key="nf_stage2_defer_missing",
                )
                if st.button(
                    "RETIRAR SELECIONADAS DESTE LOTE",
                    disabled=not bool(_ignore_labels),
                    use_container_width=True,
                    key="nf_stage2_defer_missing_button",
                ):
                    _ignored_keys = {_missing_options[x] for x in _ignore_labels}
                    _active = set(st.session_state.get("nf_selected_flow_keys") or set())
                    _remaining = _active - _ignored_keys
                    if not _remaining:
                        st.error("O lote não pode ficar vazio. Retorne à base para escolher outras NFs.")
                    else:
                        st.session_state.nf_selected_flow_keys = _remaining
                        st.session_state.nf_stage2_batch_keys = set(_remaining)
                        _snapshot = st.session_state.get("nf_stage2_batch_snapshot")
                        if isinstance(_snapshot, pd.DataFrame):
                            st.session_state.nf_stage2_batch_snapshot = _snapshot.loc[
                                _snapshot.apply(flow_nf_key, axis=1).isin(_remaining)
                            ].copy().reset_index(drop=True)
                        st.session_state.nf_stage1_selection = set(_remaining)
                        st.session_state.nf_stage1_selection_draft = None
                        st.session_state.nf_stage1_selection_saved = True
                        st.session_state["_nf_stage1_editor_rev"] = (
                            int(st.session_state.get("_nf_stage1_editor_rev") or 0) + 1
                        )
                        st.session_state["_nf_stage2_deferred_message"] = (
                            f"{len(_ignored_keys)} NF(s) retiradas somente do lote atual. "
                            "Permanecem pendentes na base; nenhum documento foi apagado."
                        )
                        st.rerun()

        def _xml_label(row):
            original = str(row.get("arquivo_original") or "").strip()
            parts = [part.strip() for part in original.split(" + ") if part.strip()]
            xml_parts = [part for part in parts if part.lower().endswith(".xml")]
            if xml_parts:
                return xml_parts[0]
            if "XML" in str(row.get("origem_dados") or "").upper():
                return original or "XML VINCULADO"
            return "SEM XML"

        def _stamp_summary(row):
            arrival = (
                normalized_business_date(row.get("pre_nota_em"))
                or normalized_business_date(row.get("pre_nota_data"))
            )
            nature = str(row.get("natureza") or "").strip()
            cr = str(row.get("cr") or "").strip()
            desc_cr = str(row.get("desc_cr") or "").strip()
            receiver = str(
                row.get("pre_nota_recebedor")
                or row.get("recebedor")
                or ""
            ).strip()

            missing = []
            if not arrival:
                missing.append("DATA")
            if not nature:
                missing.append("NATUREZA")
            if not cr:
                missing.append("CR")
            if not desc_cr:
                missing.append("DESC. CR")
            if not receiver:
                missing.append("RECEBEDOR")

            if missing:
                return "INCOMPLETO · " + ", ".join(missing)

            return (
                f"COMPLETO · {arrival:%d/%m/%Y} · CR {cr} · "
                f"{desc_cr} · {nature} · {receiver}"
            )

        pending_mask = treatment_mask(merged)
        summary_rows = []
        for idx, row in merged.iterrows():
            score = int(
                row.get("confianca")
                or row.get("vinculo_fornecedor_score")
                or 0
            )
            if score >= 90:
                confidence = f"ALTA · {score}%"
            elif score >= 75:
                confidence = f"MÉDIA · {score}%"
            else:
                confidence = f"ATENÇÃO · {score}%"

            validated = not bool(pending_mask.loc[idx])
            summary_rows.append({
                "NF": normalized_nf(row.get("numero_nf")),
                "XML": _xml_label(row),
                "CARIMBO COMPLETO": _stamp_summary(row),
                "CONFIANÇA": confidence,
                "STATUS": "VALIDADO" if validated else "ATENÇÃO",
                "PENDÊNCIA": str(row.get("validacao") or "").strip(),
            })

        st.markdown("#### NFs VINCULADAS")
        _setta_dataframe(
            pd.DataFrame(summary_rows),
            use_container_width=True,
            hide_index=True,
            column_config={
                "NF": "NF",
                "XML": st.column_config.TextColumn(
                    "XML VINCULADO",
                    width="large",
                ),
                "CARIMBO COMPLETO": st.column_config.TextColumn(
                    "CARIMBO",
                    width="large",
                ),
                "CONFIANÇA": "CONFIANÇA",
                "STATUS": "STATUS",
                "PENDÊNCIA": st.column_config.TextColumn(
                    "PENDÊNCIA",
                    width="large",
                ),
            },
        )

        pending = merged.loc[pending_mask].copy()
        if not pending.empty:
            with st.expander(
                f"TRATAR ATENÇÕES ({len(pending)})",
                expanded=True,
            ):
                st.caption(
                    "Somente as linhas com atenção aparecem aqui. "
                    "As linhas sem pendência já ficam validadas automaticamente."
                )
                treatment_cols = [
                    col for col in [
                        "arquivo_original",
                        "vencimento",
                        "numero_nf",
                        "cnpj_fornecedor",
                        "fornecedor_padrao",
                        "pre_nota_recebedor",
                        "empresa_sigla",
                        "natureza",
                        "status",
                        "validacao",
                    ]
                    if col in pending.columns
                ]
                treatment_editor = _setta_data_editor(
                    pending[treatment_cols],
                    use_container_width=True,
                    hide_index=True,
                    num_rows="fixed",
                    key="stage2_attention_editor",
                    disabled=[
                        col for col in treatment_cols
                        if col in {
                            "arquivo_original",
                            "natureza",
                            "validacao",
                        }
                    ],
                    column_config={
                        "arquivo_original": st.column_config.TextColumn(
                            "ARQUIVO",
                            width="large",
                        ),
                        "vencimento": st.column_config.DateColumn(
                            "VENCIMENTO",
                            format="DD/MM/YYYY",
                        ),
                        "numero_nf": "NF",
                        "cnpj_fornecedor": "CNPJ",
                        "fornecedor_padrao": st.column_config.TextColumn(
                            "FORNECEDOR",
                            width="large",
                        ),
                        "pre_nota_recebedor": "RECEBEDOR",
                        "empresa_sigla": st.column_config.SelectboxColumn(
                            "EMPRESA",
                            options=["SEN", "SEE", "STA"],
                        ),
                        "natureza": st.column_config.TextColumn(
                            "NATUREZA",
                            width="medium",
                        ),
                        "status": st.column_config.SelectboxColumn(
                            "STATUS",
                            options=["REVISAR", "APROVADO"],
                        ),
                        "validacao": st.column_config.TextColumn(
                            "PENDÊNCIA",
                            width="large",
                        ),
                    },
                )

                if st.button(
                    "APLICAR CORREÇÕES",
                    type="primary",
                    use_container_width=True,
                    key="apply_stage2_attention",
                ):
                    updated = merged.copy()
                    editable_cols = [
                        "vencimento",
                        "numero_nf",
                        "cnpj_fornecedor",
                        "fornecedor_padrao",
                        "pre_nota_recebedor",
                        "empresa_sigla",
                        "status",
                    ]
                    for idx in treatment_editor.index:
                        for col in editable_cols:
                            if col in treatment_editor.columns:
                                updated.loc[idx, col] = treatment_editor.loc[idx, col]

                    updated = recalc(apply_cross_checks(updated))
                    for idx in treatment_editor.index:
                        if idx not in updated.index:
                            continue
                        validation = str(updated.loc[idx, "validacao"] or "").strip()
                        final_name = str(
                            updated.loc[idx, "nome_sugerido"] or ""
                        ).strip()
                        if not validation and final_name:
                            updated.loc[idx, "status"] = "APROVADO"

                    st.session_state.analysis = recalc(updated)
                    st.session_state.pop("stage2_attention_editor", None)
                    st.rerun()
        else:
            st.success(
                f"{len(merged)} NF(s) validadas automaticamente e prontas "
                "para a etapa de arquivo final."
            )

    # Todos os XMLs/documentos não vinculados ficam em um único quadro recolhido.
    exceptions = []
    rejected = list(st.session_state.get("prefilter_rejected") or [])
    ignored = list(st.session_state.get("document_ignored_items") or [])
    cte_rejected = list(st.session_state.get("cte_rejected") or [])
    cte_non_setta = list(st.session_state.get("cte_ignored_non_setta") or [])

    for item in rejected:
        exceptions.append({
            "arquivo": item.get("arquivo") or "XML/PDF",
            "tipo": item.get("tipo") or "NF-e",
            "motivo": item.get("motivo") or "SEM VÍNCULO AUTOMÁTICO",
            "file_id": item.get("file_id") or "",
        })
    for item in ignored:
        exceptions.append({
            "arquivo": item.get("arquivo") or "DOCUMENTO",
            "tipo": item.get("tipo") or "DOCUMENTO",
            "motivo": item.get("motivo") or "IGNORADO",
            "file_id": "",
        })
    for item in cte_rejected:
        exceptions.append({
            "arquivo": item.get("arquivo") or "CT-e",
            "tipo": item.get("tipo") or "CT-e",
            "motivo": item.get("motivo") or "SEM VÍNCULO",
            "file_id": "",
        })
    for item in cte_non_setta:
        exceptions.append({
            "arquivo": item.get("arquivo") or "CT-e",
            "tipo": "CT-e",
            "motivo": (
                "TOMADOR NÃO CONFIRMADO COMO SETTA · "
                + str(item.get("tomador") or "")
            ).strip(),
            "file_id": "",
        })

    if exceptions:
        with st.expander(
            f"XMLs / DOCUMENTOS NÃO VINCULADOS ({len(exceptions)})",
            expanded=False,
        ):
            exc_view = pd.DataFrame(exceptions)
            _setta_dataframe(
                exc_view[["arquivo", "tipo", "motivo"]],
                use_container_width=True,
                hide_index=True,
                column_config={
                    "arquivo": st.column_config.TextColumn(
                        "ARQUIVO",
                        width="large",
                    ),
                    "tipo": "TIPO",
                    "motivo": st.column_config.TextColumn(
                        "MOTIVO",
                        width="large",
                    ),
                },
            )

            file_store = st.session_state.get("prefilter_files") or {}
            recoverable = [
                item for item in rejected
                if str(item.get("file_id") or "") in file_store
                and str(
                    (file_store.get(str(item.get("file_id") or "")) or {})
                    .get("ext") or ""
                ).lower() == ".xml"
            ]
            if recoverable:
                st.markdown("##### RESGATAR XML")
                recover_map = {
                    f"{item.get('arquivo') or 'XML'} · NF {item.get('nf') or '-'}":
                    str(item.get("file_id") or "")
                    for item in recoverable
                }
                selected_file_label = st.selectbox(
                    "XML NÃO VINCULADO",
                    list(recover_map.keys()),
                    key="stage2_recover_xml",
                )

                target_map = {}
                for idx, row in pending_base.iterrows():
                    label = (
                        f"NF {normalized_nf(row.get('numero_nf'))} · "
                        f"{pre_supplier_name(row)}"
                    )
                    target_map[f"{idx}::{label}"] = row

                selected_target = st.selectbox(
                    "VINCULAR À NF",
                    list(target_map.keys()),
                    format_func=lambda value: value.split("::", 1)[-1],
                    key="stage2_recover_target",
                )

                if st.button(
                    "VINCULAR XML SELECIONADO",
                    type="primary",
                    use_container_width=True,
                    key="stage2_recover_button",
                ):
                    try:
                        file_id = recover_map[selected_file_label]
                        stored_file = file_store[file_id]
                        xml_data = extract_nfe_processing_data(
                            stored_file.get("raw") or b""
                        )
                        target_pre = target_map[selected_target]
                        group = {
                            "pre": target_pre,
                            "xmls": [{
                                "file_id": file_id,
                                "name": stored_file.get("name") or "arquivo.xml",
                                "raw": stored_file.get("raw") or b"",
                                "data": xml_data,
                                "score": 100,
                            }],
                            "pdfs": [],
                        }
                        row, stored = _build_hybrid_nf_document(group)
                        row["status"] = "REVISAR"
                        current = st.session_state.analysis.copy()
                        appended = pd.DataFrame([row])
                        combined = (
                            pd.concat([current, appended], ignore_index=True)
                            if isinstance(current, pd.DataFrame) and not current.empty
                            else appended
                        )
                        st.session_state.analysis = recalc(
                            apply_cross_checks(combined)
                        )
                        st.session_state.pdfs[row["file_id"]] = stored
                        st.session_state.prefilter_rejected = [
                            item for item in rejected
                            if str(item.get("file_id") or "") != file_id
                        ]
                        st.success("XML vinculado. A linha foi enviada para validação.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Não foi possível vincular o XML: {exc}")

    if cte_links:
        st.caption(
            f"{len(cte_links)} CT-e(s) vinculados automaticamente às NFs selecionadas."
        )



def _persist_and_release_nf_zip(outputs: dict, manifest: list[dict]) -> None:
    """Não disponibilizar ZIP até comprovar a gravação dos registros no banco."""
    if not outputs or not manifest:
        raise RuntimeError("O lote não contém arquivos e registros válidos.")
    audit = dict(st.session_state.get("last_generation_audit") or {})
    if SAVE_NF_HISTORY:
        result = db.persist_generated_batch(manifest)
        audit["documentos_reutilizados"] = result["reused"]
        audit["registros_persistidos"] = len(result["records"])
        st.session_state.history.extend(result["records"])
        _invalidate_process_cache()
    else:
        st.session_state.current_test_manifest = [
            {**row, "id": str(row.get("id") or uuid.uuid4())} for row in manifest
        ]
        audit["registros_persistidos"] = len(manifest)
    audit["lote_persistido"] = True
    st.session_state.last_generation_audit = audit
    st.session_state.zip_outputs = outputs
    st.session_state.nf_flow_stage = 3


def _render_persisted_nf_zip() -> None:
    audit = st.session_state.get("last_generation_audit") or {}
    if audit:
        st.success(
            "ARQUIVOS GERADOS · "
            f"NF {audit.get('nf_geradas', 0)} · "
            f"CT-e {audit.get('cte_gerados', 0)}"
        )

    all_zips_buffer = io.BytesIO()
    with zipfile.ZipFile(
        all_zips_buffer,
        "w",
        compression=zipfile.ZIP_STORED,
    ) as master_zip:
        for zip_name, zip_bytes in st.session_state.zip_outputs.items():
            master_zip.writestr(zip_name, zip_bytes)

    all_zips_name = (
        f"{now_local():%d-%m-%Y} - ARQUIVOS PRONTOS - NOTAS FISCAIS.zip"
    )
    st.download_button(
        "BAIXAR ARQUIVO PRONTO",
        all_zips_buffer.getvalue(),
        file_name=all_zips_name,
        mime="application/zip",
        type="primary",
        use_container_width=True,
        key="stage3_download_ready_files",
                on_click="ignore",
    )

    with st.expander(
        "DOWNLOADS POR PACOTE",
        expanded=False,
    ):
        for zip_name, zip_bytes in st.session_state.zip_outputs.items():
            st.download_button(
                zip_name,
                zip_bytes,
                file_name=zip_name,
                mime="application/zip",
                use_container_width=True,
                key=f"stage3_download_{zip_name}",
                    on_click="ignore",
            )

    batch_id = str(audit.get("lote_id") or "")
    try:
        # A tabela de confirmação usa o banco, não o manifesto sem IDs
        # nem um histórico em cache potencialmente desatualizado.
        if SAVE_NF_HISTORY:
            batch_records = pd.DataFrame(db.list_process_batch(batch_id))
        else:
            batch_records = pd.DataFrame(st.session_state.get("current_test_manifest") or [])
        if batch_records.empty:
            raise RuntimeError("Nenhum registro persistido para o lote.")
    except Exception as exc:
        st.error(f"Não foi possível consultar a confirmação do lote {batch_id}: {exc}")
        st.info("Não reinicie a geração. Atualize a consulta ao banco.")
        if st.button("ATUALIZAR CONFIRMAÇÃO DO LOTE", key="retry_batch_confirmation"):
            _invalidate_process_cache()
            st.rerun()
        return

    reused = audit.get("documentos_reutilizados") or []
    if reused:
        st.info(
            f"{len(reused)} documento(s) fiscal(is) já registrado(s) em outro lote "
            "acompanham este ZIP, sem duplicar seu histórico ou alterar seu envio original."
        )
        _setta_dataframe(pd.DataFrame(reused), hide_index=True, use_container_width=True)
        st.caption("Se algum CT-e reutilizado ainda não tiver envio confirmado, confira seu lote original em Pendências.")
    awaiting = _awaiting_send_records(batch_records)
    if not awaiting.empty:
        st.warning(f"AGUARDANDO DECISÃO · LOTE {batch_id} · {len(awaiting)} DOCUMENTO(S)")
        st.session_state["_nf_send_confirmation_batch"] = batch_id
        render_send_and_tracking_stage(awaiting)
    else:
        st.success("Todos os documentos novos deste lote já tiveram o envio confirmado.")
        if st.button(
            "INICIAR NOVO FLUXO",
            use_container_width=True,
            key="stage3_start_new_flow",
        ):
            _reset_nf_session_flow()
            st.rerun()



def render_ready_file_stage() -> None:
    section_band(
        "03 · FINALIZAÇÃO",
        "ARQUIVO PRONTO PARA IMPORTAÇÃO",
        "GERAÇÃO, DOWNLOAD E CONFIRMAÇÃO FINAL",
    )

    current_records = current_process_records_for_tests()
    awaiting_remote = _awaiting_send_records(current_records)
    frame = st.session_state.get("analysis")
    audit = st.session_state.get("last_generation_audit") or {}
    selected_batch = str(st.session_state.get("_nf_send_confirmation_batch") or "")
    # Um lote já gravado não depende mais das pré-notas dinâmicas nem
    # da revalidação fiscal: o usuário precisa apenas baixar e decidir.
    if st.session_state.get("zip_outputs") and audit.get("lote_persistido") and (
        not selected_batch or selected_batch == str(audit.get("lote_id") or "")
    ):
        _render_persisted_nf_zip()
        return
    # ZIPs de sessões antigas que falharam na gravação não são confiáveis.
    if st.session_state.get("zip_outputs") and not audit.get("lote_persistido"):
        st.session_state.zip_outputs = {}
        st.warning("O arquivo anterior não teve sua persistência confirmada. Gere novamente após a correção.")
    if selected_batch or not isinstance(frame, pd.DataFrame) or frame.empty:
        if not awaiting_remote.empty:
            st.warning(
                "Somente os REGISTROS do lote foram recuperados do banco. "
                "Os PDFs e ZIPs não estão disponíveis neste computador. "
                "Não confirme envio de arquivos que não foram baixados e encaminhados."
            )
            _selected_batch=str(
                st.session_state.get("_nf_send_confirmation_batch") or ""
            )
            if _selected_batch and "lote_id" in awaiting_remote.columns:
                awaiting_remote=awaiting_remote[
                    awaiting_remote["lote_id"].fillna("").astype(str).replace("", "SEM IDENTIFICAÇÃO").eq(_selected_batch)
                ].copy()
            if awaiting_remote.empty:
                st.warning("O lote selecionado não possui registros aguardando envio.")
                return
            render_send_and_tracking_stage(awaiting_remote)
            return
        st.warning(
            "Nenhuma NF validada está disponível. Volte à etapa de documentos."
        )
        return

    merged = recalc(apply_cross_checks(frame.copy()))
    st.session_state.analysis = merged
    if _expire_stale_nf_zip():
        st.warning(
            "ZIP anterior invalidado após mudança do lote ou atualização da "
            "validação. Refaça a conferência e gere um novo arquivo."
        )

    _current_selection=selected_pending_pre_notes()
    _lot_audit=_audit_selected_nf_batch(_current_selection,merged)
    _show_nf_batch_audit(_lot_audit)
    if (
        _lot_audit["selecionadas"] == 0
        or _lot_audit["faltantes"]
        or _lot_audit["extras"]
        or _selected_nf_selection_gaps()
    ):
        st.error(
            "O LOTE NÃO ESTÁ COMPLETO. A Etapa 3 foi bloqueada "
            "para impedir gerar um arquivo com NFs omitidas. "
            "Volte à Etapa 2 e confira os números listados acima."
        )
        return

    invalid_mask = treatment_mask(merged)
    duplicate = (
        merged["nome_sugerido"]
        .fillna("")
        .astype(str)
        .str.strip()
        .duplicated(keep=False)
        & merged["nome_sugerido"].fillna("").astype(str).str.strip().ne("")
    )

    if invalid_mask.any() or duplicate.any():
        details=merged.loc[invalid_mask | duplicate].copy()
        st.warning(
            f"{len(details)} NF(s) com pendência impedem a geração. "
            "Corrija vencimento e demais campos obrigatórios na Etapa 2."
        )
        st.dataframe(
            details[[col for col in ("numero_nf","validacao","vencimento","status")
                     if col in details.columns]],
            use_container_width=True,hide_index=True,
        )
        return

    summary_cols = [
        col for col in [
            "numero_nf",
            "fornecedor_padrao",
            "empresa_sigla",
            "natureza",
            "prioridade_mrp",
            "nome_sugerido",
        ]
        if col in merged.columns
    ]
    if not st.session_state.get("zip_outputs"):
        st.markdown("#### PRIORIDADE MANUAL · CONFIRMAÇÃO FINAL")
        st.caption(
            "As prioridades calculadas pelo MRP não podem ser removidas. "
            "Marque outras NFs na coluna PRIORIDADE MANUAL e salve antes "
            "de gerar o ZIP. Para matéria-prima, ambas seguem na pasta URGENTES."
        )
        _priority_columns = [
            col for col in (
                "file_id", "numero_nf", "fornecedor_padrao", "empresa_sigla",
                "natureza", "prioridade_mrp_base", "prioridade_manual",
                "prioridade_mrp", "nome_sugerido",
            ) if col in merged.columns
        ]
        _priority_frame = merged[_priority_columns].copy()
        _priority_frame["prioridade_manual"] = (
            merged.get("prioridade_manual", pd.Series(False, index=merged.index))
            .fillna(False).astype(bool)
        )
        with st.form("stage3_final_priority_form"):
            _edited_priority = _setta_data_editor(
                _priority_frame,
                use_container_width=True, hide_index=True, num_rows="fixed",
                key="stage3_final_priority_editor",
                disabled=[col for col in _priority_frame.columns
                          if col != "prioridade_manual"],
                column_config={
                    "file_id": None,
                    "numero_nf": "NF",
                    "fornecedor_padrao": st.column_config.TextColumn(
                        "FORNECEDOR", width="large"
                    ),
                    "prioridade_mrp_base": st.column_config.CheckboxColumn(
                        "PRIORIDADE MRP", disabled=True
                    ),
                    "prioridade_manual": st.column_config.CheckboxColumn(
                        "PRIORIDADE MANUAL",
                        help="Adiciona NF sem prioridade MRP ao pacote urgente."
                    ),
                    "prioridade_mrp": st.column_config.CheckboxColumn(
                        "PRIORIDADE FINAL", disabled=True
                    ),
                    "nome_sugerido": st.column_config.TextColumn(
                        "ARQUIVO FINAL", width="large"
                    ),
                },
            )
            _save_stage3_priority = st.form_submit_button(
                "SALVAR PRIORIDADES DA CONFERÊNCIA FINAL",
                use_container_width=True,
            )
        if _save_stage3_priority:
            try:
                _new_priority = apply_final_manual_priorities(
                    merged, _edited_priority
                )
                st.session_state.analysis = recalc(
                    apply_cross_checks(_new_priority)
                )
                st.session_state.pop("stage3_final_priority_editor", None)
                st.rerun()
            except Exception as _priority_error:
                st.error(f"Não foi possível salvar prioridades: {_priority_error}")
                return
    else:
        _setta_dataframe(
            merged[summary_cols],
            use_container_width=True, hide_index=True,
            column_config={
                "numero_nf": "NF",
                "fornecedor_padrao": st.column_config.TextColumn(
                    "FORNECEDOR", width="large"
                ),
                "empresa_sigla": "EMPRESA",
                "natureza": st.column_config.TextColumn(
                    "NATUREZA", width="medium"
                ),
                "prioridade_mrp": st.column_config.CheckboxColumn(
                    "PRIORIDADE FINAL"
                ),
                "nome_sugerido": st.column_config.TextColumn(
                    "ARQUIVO FINAL", width="large"
                ),
            },
        )

    # Conferência fiscal: mostrar referências integrais do XML, não apenas
    # as NFs que conseguiram vínculo com a seleção corrente.
    linked_ctes = list(st.session_state.get("cte_links") or [])
    if linked_ctes:
        selected_rows = merged.to_dict("records")
        verified_remessas = dict(st.session_state.get("cte_auxiliary_remessas") or {})
        candidate_remessas = {}
        mapped_nf = {
            str(row.get("file_id") or ""): normalized_nf(row.get("numero_nf"))
            for _, row in merged.iterrows()
        }
        cte_preview = []
        cte_outside_selection = []
        cte_other_references = []
        for cte in linked_ctes:
            linked_ids = [
                str(value) for value in (cte.get("linked_file_ids") or [])
                if str(value).strip()
            ]
            covered = cte_reference_coverage(
                cte, selected_rows, verified_remessas
            )
            for missing_number in covered["missing"]:
                for ref in cte.get("refs_nfe") or []:
                    ref = digits_only(ref)
                    if (len(ref) == 44 and ref[20:22] == "55"
                            and normalized_nf(ref[25:34]) == missing_number):
                        # Somente fornecedor das NFs do MESMO CT-e pode ser
                        # referência para conferência de remessa sem pré-nota.
                        same_cte_issuers = {
                            digits_only(row.get("cnpj_fornecedor"))
                            for row in selected_rows
                            if digits_only(row.get("chave_nfe")) in {
                                digits_only(x) for x in cte.get("refs_nfe") or []
                            } and len(digits_only(row.get("cnpj_fornecedor"))) == 14
                        }
                        if not same_cte_issuers:
                            same_cte_issuers = {
                                digits_only(row.get("cnpj_fornecedor"))
                                for row in selected_rows
                                if normalized_nf(row.get("numero_nf")) in covered["covered"]
                                and len(digits_only(row.get("cnpj_fornecedor"))) == 14
                            }
                        if same_cte_issuers:
                            candidate_remessas.setdefault(ref, set()).update(
                                same_cte_issuers
                            )
            # XML: a coluna registra TODOS os documentos fiscais referenciados,
            # mesmo que nenhum deles esteja selecionado para este lote.
            has_refs = bool(cte.get("refs_nfe"))
            if has_refs:
                all_numbers = list(dict.fromkeys(covered["cited"]))
                in_batch = list(dict.fromkeys(covered["covered"]))
                aux_in_batch = list(dict.fromkeys(covered["auxiliary"]))
                absent = list(dict.fromkeys(covered["missing"]))
                invalid_refs = covered["invalid"]
            else:
                # DACTE em PDF pode não expor as chaves; nesses casos exigir
                # associação segura por ID local, nunca só nome ou número.
                in_batch = sorted({
                    mapped_nf.get(file_id, "") for file_id in linked_ids
                    if mapped_nf.get(file_id, "")
                })
                aux_in_batch = []
                all_numbers = in_batch
                absent = []
                invalid_refs = []
                if not in_batch or len(set(linked_ids) - set(mapped_nf)) > 0:
                    absent = ["VÍNCULO NÃO CONFIRMADO"]

            supplier = (
                cte_supplier_from_rows(cte, selected_rows)
                or str(cte.get("fornecedor_vinculado") or "").strip()
            )
            cte_number = str(cte.get("numero_cte") or "").strip()
            try:
                preview_name = cte_zip_safe_name(
                    str(cte.get("arquivo_final") or cte.get("arquivo_original") or ""),
                    cte_number,
                    str(cte.get("transportadora") or ""),
                    all_numbers,
                    str(cte.get("chave_cte") or ""),
                    supplier,
                )
            except ValueError as exc:
                preview_name = f"ERRO DE RENOMEAÇÃO: {exc}"
                invalid_refs.append("NOME INCOMPATÍVEL")
            # A cobertura parcial não invalida um CT-e: outras NF-es
            # continuam listadas no XML, mas não devem entrar neste ZIP.
            # Apenas vínculo inexistente ou referência inválida bloqueia.
            blocked = bool(invalid_refs or not in_batch)
            if blocked:
                cte_outside_selection.append({
                    "CT-e": cte_number,
                    "Motivo": (
                        ", ".join(invalid_refs) if invalid_refs
                        else "NENHUMA NF VALIDADA NESTA CARGA"
                    ),
                })
            elif absent:
                cte_other_references.append({
                    "CT-e": cte_number,
                    "NFs não selecionadas": ", ".join(absent),
                })
            cte_preview.append({
                "CT-e": cte_number,
                "TRANSPORTADORA (EMITENTE CT-e)": str(cte.get("transportadora") or ""),
                "FORNECEDOR DAS NFs": supplier or "NÃO CONFIRMADO",
                "TODAS AS NFs DO CT-e": ", ".join(all_numbers) or "SEM CHAVES NO XML",
                "NFs NESTE LOTE": ", ".join(in_batch),
                "REMESSAS SEM PRÉ-NOTA": ", ".join(aux_in_batch),
                "NFs FORA DO LOTE": ", ".join(absent),
                "CONFERÊNCIA": (
                    "REVISAR VÍNCULOS" if blocked
                    else ("CONFERIDO · LOTE PARCIAL" if absent else "CONFERIDO")
                ),
                "ARQUIVO DACTE": preview_name,
            })
        st.markdown("#### CT-e VINCULADOS ÀS NFs DESTE LOTE")
        st.caption(
            "TRANSPORTADORA é quem emitiu o CT-e. FORNECEDOR é o emitente "
            "da mercadoria nas NFs. O CT-e pode citar outras notas além "
            "das selecionadas; basta um vínculo fiscal exato com esta carga. "
            "As demais referências permanecem no documento original."
        )
        _setta_dataframe(
            pd.DataFrame(cte_preview),
            use_container_width=True, hide_index=True, height=300,
        )
        if cte_outside_selection:
            st.error(
                f"{len(cte_outside_selection)} CT-e(s) sem vínculo fiscal "
                "válido com a carga atual ou com referência inválida. "
                "ZIP BLOQUEADO até corrigir esses vínculos."
            )
            _setta_dataframe(
                pd.DataFrame(cte_outside_selection),
                use_container_width=True, hide_index=True,
            )
            return
        if cte_other_references:
            st.info(
                f"{len(cte_other_references)} CT-e(s) citam NF-es que não "
                "serão enviadas nesta carga. Os DACTEs serão mantidos "
                "integrais, e as outras NF-es não serão incluídas "
                "automaticamente. Essa situação não bloqueia o ZIP."
            )
            _setta_dataframe(
                pd.DataFrame(cte_other_references),
                use_container_width=True, hide_index=True,
            )
        if candidate_remessas:
            with st.expander("REMESSAS SEM PRÉ-NOTA (INCLUSÃO OPCIONAL)", expanded=False):
                st.caption(
                    "REMESSAS SEM PRÉ-NOTA · O aplicativo consultará cada chave "
                    "de NF-e na Biblioteca XML e só incluirá documentos cuja "
                    "natureza fiscal indique REMESSA e cujo fornecedor confira "
                    "com as NFs deste CT-e. Elas não terão cobrança de lançamento."
                )
                if st.button(
                    "VALIDAR E INCLUIR REMESSAS SEM PRÉ-NOTA",
                    key="stage3_accept_verified_remessas",
                    use_container_width=True,
                ):
                    try:
                        additions = {}
                        for key, suppliers in candidate_remessas.items():
                            if key in verified_remessas:
                                continue
                            additions[key] = load_auxiliary_remessa(
                                key, set(candidate_remessas), suppliers
                            )
                        st.session_state.cte_auxiliary_remessas = {
                            **verified_remessas, **additions
                        }
                        st.success(
                            f"{len(additions)} remessa(s) fiscalmente "
                            "confirmada(s) e separada(s) das pré-notas."
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(
                            f"A remessa não foi liberada: {exc}. Nenhum "
                            "documento desse processamento foi incluído."
                        )
    else:
        st.caption("NENHUM CT-e VINCULADO A ESTE LOTE.")

    cte_readiness = _cte_zip_readiness()
    if cte_readiness["expected"]:
        st.caption(
            f"BIBLIOTECA CT-e · {cte_readiness['expected']} encontrado(s) · "
            f"{cte_readiness['linked']} vinculado(s) · "
            f"{cte_readiness['excluded']} fora do escopo do tomador · "
            f"{len(cte_readiness['missing'])} pendente(s)"
        )
    if cte_readiness["errors"]:
        for message in cte_readiness["errors"]:
            st.error(message)
        return

    if not st.session_state.get("zip_outputs"):
        if st.button(
            "GERAR ARQUIVO PRONTO PARA IMPORTAÇÃO",
            type="primary",
            use_container_width=True,
            key="stage3_generate_ready_files",
        ):
            try:
                outputs, manifest = make_zip_outputs(merged)
                _persist_and_release_nf_zip(outputs, manifest)
                st.rerun()
            except Exception as exc:
                st.session_state.zip_outputs = {}
                st.error(f"Falha ao gerar ou registrar o lote: {exc}")
                st.warning("Nenhum download foi liberado sem confirmação da gravação no banco.")
        return




def render_file_processing():
    _render_nfs_sources_status()
    st.markdown('<div class="topic-divider"></div>', unsafe_allow_html=True)

    api_material_carga = _cached_materials_api_status() or {}
    api_material_available = bool(
        api_material_carga.get("disponivel")
    )

    pre_file = None
    nf_file = None
    material_file = None
    supplier_file = None
    analyze_bases = False

    with st.expander("CONTINGÊNCIA MANUAL", expanded=False):
        r1, r2 = st.columns(2)
        pre_file = r1.file_uploader(
            "MES PRÉ NOTAS",
            type=["csv", "xlsx", "xls", "xlt", "xltx"],
            key="base_pre_file",
        )
        nf_file = r2.file_uploader(
            "NF / STSUP01",
            type=["xlsx", "xltx", "xls", "csv"],
            key="base_nf_file",
        )
        c1, c2 = st.columns(2)
        material_file = c1.file_uploader(
            "MATERIAIS",
            type=["xlsx", "xltx", "xls", "csv"],
            key="base_material_file",
        )
        supplier_file = c2.file_uploader(
            "FORNECEDORES",
            type=["csv", "xlsx", "xls", "xlt", "xltx"],
            key="base_supplier_file",
        )
        ready = bool(
            pre_file
            and nf_file
            and (api_material_available or material_file)
        )
        analyze_bases = st.button(
            "PROCESSAR CONTINGÊNCIA",
            type="primary",
            use_container_width=True,
            disabled=not ready,
            key="analyze_base_reports",
        )

    # Cadastro de fornecedores pode ser validado/substituído sem os outros três
    # relatórios. Reutiliza a validação, a prévia e a confirmação já existentes.
    if supplier_file is not None:
        st.caption(
            "FORNECEDORES · IMPORTAÇÃO INDEPENDENTE — "
            "não é necessário carregar Pré-notas, NF/STSUP01 ou Materiais."
        )
        render_suppliers_feed(upload=supplier_file)

    if analyze_bases:
        # Uma nova análise de base invalida qualquer lote documental anterior.
        st.session_state.analysis = pd.DataFrame()
        st.session_state.pdfs = {}
        st.session_state.zip_outputs = {}
        st.session_state.prefilter_rejected = []
        st.session_state.prefilter_resolved = []
        st.session_state.prefilter_files = {}
        st.session_state.prefilter_stats = {}
        st.session_state.cte_links = []
        st.session_state.cte_auxiliary_remessas = {}
        st.session_state.cte_rejected = []
        st.session_state.cte_outputs = {}
        st.session_state.cte_ignored_count = 0
        st.session_state.cte_ignored_non_setta = []
        st.session_state.document_link_stats = {}
        st.session_state.document_upload_cache = []
        st.session_state.document_reprocess_needed = False
        st.session_state.pop("pending_fiscal_documents", None)
        st.session_state.current_test_manifest = []
        st.session_state.base_analysis_ready = False
        st.session_state.base_analysis_missing_mrp = pd.DataFrame()
        st.session_state.excluded_flow_keys = set()

        try:
            with st.spinner("Analisando relatórios e calculando o impacto MRP..."):
                # Fornecedores: atualização opcional antes dos cruzamentos.
                if supplier_file:
                    raw_sup, _ = read_uploaded_table(supplier_file, header_row=None)
                    supplier_check = validate_supplier_report(raw_sup)
                    if not supplier_check["clean"].empty and not supplier_check["conflicts"].empty:
                        raise ValueError(
                            f"{supplier_check['stats']['conflitos']} CNPJ(s) têm "
                            "razões sociais conflitantes. Valide a base de "
                            "fornecedores separadamente antes de prosseguir."
                        )
                    clean_sup = supplier_check["clean"]
                    final_sup = supplier_dataframe(clean_sup)
                    if db.configured():
                        db.replace_suppliers(
                            final_sup.to_dict("records"),
                            supplier_file.name,
                            supplier_check["stats"],
                        )
                        _invalidate_suppliers_cache()
                    st.session_state.suppliers = final_sup
                    st.session_state.suppliers_db_loaded = True

                # Pré-notas.
                temp_pre, _ = read_uploaded_table(pre_file, header_row=None)
                if temp_pre.shape[1] < 6:
                    raise ValueError(
                        "O relatório de Pré-notas precisa conter pelo menos as colunas A até F."
                    )

                normalized_pre = pd.DataFrame({
                    "data_pre_nota": pd.to_datetime(
                        temp_pre.iloc[:, 0],
                        errors="coerce",
                        dayfirst=True,
                    ).dt.date,
                    "recebedor": temp_pre.iloc[:, 1].fillna("").astype(str).str.strip(),
                    "numero_nf": temp_pre.iloc[:, 2].map(normalized_nf),
                    "fornecedor": temp_pre.iloc[:, 3].fillna("").astype(str).str.strip(),
                    "cnpj": temp_pre.iloc[:, 4].map(digits_only),
                    "status": temp_pre.iloc[:, 5].fillna("").astype(str).str.strip(),
                })
                normalized_pre["status_normalizado"] = normalized_pre["status"].map(
                    normalize_text
                )
                pre_valid = normalized_pre[
                    normalized_pre["status_normalizado"].eq("PRE-NOTA LANCADA")
                    & normalized_pre["numero_nf"].ne("")
                    & normalized_pre["fornecedor"].ne("")
                    & normalized_pre["data_pre_nota"].notna()
                ].copy()
                pre_valid = (
                    pre_valid.sort_values(
                        ["data_pre_nota", "numero_nf"],
                        ascending=[False, True],
                        na_position="last",
                    )
                    .drop_duplicates(
                        ["data_pre_nota", "numero_nf", "fornecedor"],
                        keep="last",
                    )
                    .drop(columns=["status_normalizado"], errors="ignore")
                    .reset_index(drop=True)
                )
                if pre_valid.empty:
                    raise ValueError(
                        "Nenhuma Pré-nota lançada válida foi encontrada no relatório."
                    )

                st.session_state.pre_notes = pre_valid
                st.session_state.pre_notes_db_loaded = True
                if SAVE_NF_HISTORY and db.configured():
                    persist_pre_notes_current(pre_file.name)

                # Impacto MRP.
                if material_file:
                    materials, mat_stats = _clean_mrp_materials_cached(
                        material_file.getvalue(),
                        material_file.name,
                    )
                    material_source_name = (
                        f"MANUAL - {material_file.name}"
                    )
                    mat_stats["fonte_materiais"] = (
                        "Arquivo manual de contingência"
                    )
                else:
                    api_material_payload = (
                        _load_materials_api_current_cached()
                    )
                    if not bool(
                        api_material_payload.get("disponivel")
                        and isinstance(
                            api_material_payload.get("carga"),
                            dict,
                        )
                    ):
                        raise RuntimeError(
                            "A carga automática de Materiais não está disponível."
                        )
                    materials, mat_stats = (
                        _clean_mrp_materials_api_snapshot(
                            api_material_payload
                        )
                    )
                    api_carga = (
                        api_material_payload.get("carga") or {}
                    )
                    material_source_name = (
                        "API Gestão de Entregas"
                        f" · carga {api_carga.get('carga_id') or '-'}"
                    )

                entries, nf_stats = _clean_mrp_nf_cached(
                    nf_file.getvalue(),
                    nf_file.name,
                    now_local().date().isoformat(),
                )
                launch_report = _extract_launch_report_cached(
                    nf_file.getvalue(),
                    nf_file.name,
                )
                detail, summary, impact_stats = _build_mrp_impact(
                    materials,
                    entries,
                )
                st.session_state.mrp_impact_detail = detail.copy()
                st.session_state.mrp_priority_summary = summary.copy()
                st.session_state.mrp_priority_stats = {
                    **mat_stats,
                    **nf_stats,
                    **impact_stats,
                }
                st.session_state.mrp_priority_files = (
                    material_source_name,
                    nf_file.name,
                )
                st.session_state.mrp_ignored_records = []

                high = (
                    summary[
                        summary["prioridade"]
                        .fillna("")
                        .astype(str)
                        .str.upper()
                        .eq("ALTA")
                    ].copy()
                    if isinstance(summary, pd.DataFrame) and not summary.empty
                    else pd.DataFrame()
                )
                st.session_state.priority_date_nf_keys = set(
                    high.get("data_nf", pd.Series(dtype=str))
                    .dropna().astype(str).tolist()
                )
                st.session_state.priority_nf_doc_keys = set()
                st.session_state.priority_nf_keys = set()
                st.session_state.priority_nf_numbers = set(
                    high.get("numero_nf", pd.Series(dtype=str))
                    .dropna().astype(str).tolist()
                )

                persisted_mrp = persist_mrp_current()
                if db.configured() and not bool(persisted_mrp.get("ok", False)):
                    raise RuntimeError(
                        "O Supabase não confirmou a gravação do cálculo MRP."
                    )

                launch_result = reconcile_launch_report(launch_report)
                st.session_state["last_launch_reconciliation"] = launch_result

                # NFs existentes no MRP mas ausentes/divergentes nas Pré-notas.
                missing_rows = []
                if isinstance(summary, pd.DataFrame) and not summary.empty:
                    for _, mrp_row in summary.iterrows():
                        match = match_mrp_to_pre_note(mrp_row, pre_valid)
                        if not match.get("matched"):
                            item = mrp_row.to_dict()
                            item["situacao_vinculo"] = str(
                                match.get("situacao") or "AUSENTE NAS PRÉ-NOTAS"
                            )
                            item["score_fornecedor"] = int(
                                match.get("score_fornecedor") or 0
                            )
                            missing_rows.append(item)

                st.session_state.base_analysis_missing_mrp = pd.DataFrame(
                    missing_rows
                )
                st.session_state.base_analysis_ready = True
                st.session_state.base_analysis_at = now_local().isoformat(
                    timespec="seconds"
                )

            st.rerun()
        except Exception as exc:
            st.session_state.base_analysis_ready = False
            st.error(f"Não foi possível concluir a análise das bases: {exc}")

    if st.session_state.get("base_analysis_ready"):
        pending_count = len(current_pending_pre_notes())
        missing = st.session_state.get("base_analysis_missing_mrp")
        missing_count = (
            len(missing)
            if isinstance(missing, pd.DataFrame)
            else 0
        )
        summary = st.session_state.get("mrp_priority_summary")
        high_count = (
            int(
                summary["prioridade"]
                .fillna("")
                .astype(str)
                .str.upper()
                .eq("ALTA")
                .sum()
            )
            if isinstance(summary, pd.DataFrame) and not summary.empty
            else 0
        )

        material_source = (
            st.session_state.get("mrp_priority_files") or ("", "")
        )[0]
        st.success(
            f"Análise concluída: {pending_count} pré-nota(s) pendente(s), "
            f"{missing_count} NF(s) do MRP sem correspondência segura e "
            f"{high_count} NF(s) com prioridade ALTA. "
            f"Materiais: {material_source or 'fonte não informada'}. "
            "As tratativas e a vinculação dos XMLs ficam em Pré-notas pendentes."
        )



def render_send_and_tracking_stage(pending_records: pd.DataFrame) -> None:
    # Etapa final do fluxo: depois de baixar/enviar os ZIPs, a confirmação
    # acontece ainda nesta aba de Pré-notas. Só após esta ação a NF entra
    # na consulta de finalizados do Dashboard.
    awaiting_send = pd.DataFrame()
    if isinstance(pending_records, pd.DataFrame) and not pending_records.empty:
        awaiting_send = pending_records.copy()
        status_series = (
            awaiting_send.get("status", pd.Series("", index=awaiting_send.index))
            .fillna("")
            .astype(str)
            .str.upper()
        )
        sent_series = awaiting_send.get(
            "enviado_em",
            pd.Series(pd.NaT, index=awaiting_send.index),
        )
        sent_series = pd.to_datetime(sent_series, errors="coerce")
        awaiting_send = awaiting_send[
            status_series.isin({"REALIZADO", "PDF CRIADO"})
            & sent_series.isna()
        ].copy()

    section_band(
        "05 · ENVIO",
        "CONFIRMAÇÃO DE ENVIO",
    )
    if awaiting_send.empty:
        empty_state("NENHUM DOCUMENTO AGUARDANDO CONFIRMAÇÃO DE ENVIO")
    else:
        send_cols = [x for x in [
            "id",
            "tipo_documento",
            "pre_nota_em",
            "numero_nf",
            "numero_cte",
            "fornecedor_padrao",
            "transportadora",
            "nfs_vinculadas",
            "natureza",
            "vencimento",
            "prioridade_mrp",
            "pdf_criado_em",
            "arquivo_final",
        ] if x in awaiting_send.columns]

        send_view = awaiting_send[send_cols].copy().reset_index(drop=True)
        if "tipo_documento" not in send_view.columns:
            send_view["tipo_documento"] = "NF-e"

        send_view["tipo_documento"] = (
            send_view["tipo_documento"]
            .fillna("NF-e")
            .astype(str)
        )
        is_cte_row = (
            send_view["tipo_documento"]
            .map(is_cte_document_type)
        )

        send_view["documento"] = send_view.apply(
            lambda row: (
                str(row.get("numero_cte") or "").strip()
                if is_cte_document_type(row.get("tipo_documento"))
                else normalized_nf(row.get("numero_nf"))
            ),
            axis=1,
        )
        send_view["parte"] = send_view.apply(
            lambda row: (
                str(row.get("transportadora") or "").strip()
                if is_cte_document_type(row.get("tipo_documento"))
                else str(row.get("fornecedor_padrao") or "").strip()
            ),
            axis=1,
        )
        send_view["vinculo"] = send_view.apply(
            lambda row: (
                str(row.get("nfs_vinculadas") or "").strip()
                if is_cte_document_type(row.get("tipo_documento"))
                else ""
            ),
            axis=1,
        )

        if "pdf_criado_em" in send_view.columns:
            send_view["pdf_criado_em"] = (
                pd.to_datetime(
                    send_view["pdf_criado_em"],
                    errors="coerce",
                    utc=True,
                )
                .dt.tz_convert(TZ)
                .dt.tz_localize(None)
            )
        if "pre_nota_em" in send_view.columns:
            send_view["pre_nota_em"] = pd.to_datetime(
                send_view["pre_nota_em"],
                errors="coerce",
            )

        sel0, sel1, sel2 = st.columns(3)
        select_all_send = sel0.checkbox(
            "MARCAR / DESMARCAR TUDO",
            value=not bool(st.session_state.get("_nf_send_confirmation_batch")),
            key="select_all_send",
        )
        select_all_nf_send = sel1.checkbox(
            "SELECIONAR TODAS AS NFs",
            value=bool(select_all_send),
            key=(
                "select_all_nf_send_"
                f"{int(bool(select_all_send))}"
            ),
        )
        select_all_cte_send = sel2.checkbox(
            "SELECIONAR TODOS OS CT-es",
            value=bool(select_all_send),
            key=(
                "select_all_cte_send_"
                f"{int(bool(select_all_send))}"
            ),
        )

        send_view.insert(
            0,
            "CONFIRMAR",
            [
                bool(select_all_cte_send)
                if is_cte
                else bool(select_all_nf_send)
                for is_cte in is_cte_row.tolist()
            ],
        )

        display_send_cols = [
            col for col in [
                "id",
                "CONFIRMAR",
                "tipo_documento",
                "pre_nota_em",
                "documento",
                "parte",
                "vinculo",
                "natureza",
                "vencimento",
                "prioridade_mrp",
                "pdf_criado_em",
                "arquivo_final",
            ]
            if col in send_view.columns
        ]
        send_view = send_view[display_send_cols]

        send_id_signature = "-".join(
            send_view.get(
                "id",
                pd.Series("", index=send_view.index),
            )
            .fillna("")
            .astype(str)
            .str[-8:]
            .tolist()
        )
        editor_key = (
            "document_send_confirmation_"
            f"{int(bool(select_all_send))}_"
            f"{'nf' if select_all_nf_send else 'n'}_"
            f"{'cte' if select_all_cte_send else 'c'}_"
            f"{len(send_view)}_{send_id_signature}"
        )
        with st.form("send_confirmation_form"):
            if st.session_state.get("_nf_send_confirmation_batch"):
                _confirm_sent_files = st.checkbox(
                    "CONFIRMO QUE OS ARQUIVOS DESTE LOTE FORAM "
                    "EFETIVAMENTE BAIXADOS E ENVIADOS.",
                    value=False,
                    key="nf_remote_confirm_sent_files",
                )
            else:
                _confirm_sent_files = True
            send_editor = _setta_data_editor(
                send_view,
                use_container_width=True,
                hide_index=True,
                disabled=[
                    x for x in send_view.columns
                    if x not in {"CONFIRMAR", "pre_nota_em"}
                ],
                key=editor_key,
                column_config={
                    "id": None,
                    "CONFIRMAR": st.column_config.CheckboxColumn(
                        "CONFIRMAR",
                        help="Marque os documentos efetivamente enviados.",
                    ),
                    "tipo_documento": st.column_config.TextColumn(
                        "TIPO",
                        width="small",
                    ),
                    "pre_nota_em": st.column_config.DateColumn(
                        "DATA DE RECEBIMENTO",
                        format="DD/MM/YYYY",
                    ),
                    "documento": st.column_config.TextColumn(
                        "NF / CT-e",
                        width="small",
                    ),
                    "parte": st.column_config.TextColumn(
                        "FORNECEDOR / TRANSPORTADORA",
                        width="large",
                    ),
                    "vinculo": st.column_config.TextColumn(
                        "NFs VINCULADAS",
                        width="medium",
                    ),
                    "natureza": st.column_config.TextColumn(
                        "NATUREZA",
                        width="medium",
                    ),
                    "vencimento": st.column_config.DateColumn(
                        "VENCIMENTO",
                        format="DD/MM/YYYY",
                    ),
                    "prioridade_mrp": st.column_config.CheckboxColumn(
                        "PRIORIDADE"
                    ),
                    "pdf_criado_em": st.column_config.DatetimeColumn(
                        "PDF CRIADO EM",
                        format="DD/MM/YYYY HH:mm",
                    ),
                    "arquivo_final": st.column_config.TextColumn(
                        "ARQUIVO",
                        width="large",
                    ),
                },
            )
            sb1, sb2, sb3 = st.columns(3)
            confirm_send = sb1.form_submit_button(
                "CONFIRMAR ENVIO DOS SELECIONADOS",
                type="primary",
                use_container_width=True,
            )
            save_receipt_dates = sb2.form_submit_button(
                "SALVAR DATAS DE RECEBIMENTO",
                use_container_width=True,
            )
            delete_send = sb3.form_submit_button(
                "EXCLUIR REGISTROS SELECIONADOS",
                use_container_width=True,
            )

        if confirm_send or delete_send or save_receipt_dates:
            if confirm_send and not _confirm_sent_files:
                st.error(
                    "Não é permitido confirmar o envio sem declarar "
                    "que os arquivos foram efetivamente encaminhados."
                )
                return
            selected_send_ids = (
                send_editor.loc[
                    send_editor["CONFIRMAR"].fillna(False).astype(bool),
                    "id",
                ]
                .dropna()
                .astype(str)
                .tolist()
                if "id" in send_editor.columns
                else []
            )

            if not selected_send_ids:
                st.warning(
                    "Selecione pelo menos um documento para executar a ação."
                )
            elif delete_send:
                try:
                    if SAVE_NF_HISTORY and db.configured():
                        result = db.delete_process_records(
                            selected_send_ids
                        )
                        _invalidate_process_cache()
                        deleted_count = int(
                            result.get("excluidos", 0)
                        )
                    else:
                        selected_set = set(selected_send_ids)
                        manifest = list(
                            st.session_state.get(
                                "current_test_manifest"
                            )
                            or []
                        )
                        before = len(manifest)
                        manifest = [
                            row
                            for row in manifest
                            if str(
                                row.get("id")
                                or row.get("file_id")
                                or ""
                            )
                            not in selected_set
                        ]
                        st.session_state.current_test_manifest = (
                            manifest
                        )
                        deleted_count = before - len(manifest)

                    st.success(
                        f"{deleted_count} registro(s) excluído(s) "
                        "do fluxo."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(
                        f"Falha ao excluir os registros: {exc}"
                    )
            else:
                try:
                    selected_rows = send_editor[
                        send_editor["CONFIRMAR"]
                        .fillna(False)
                        .astype(bool)
                    ].copy()

                    receipt_updates = []
                    for _, selected_row in selected_rows.iterrows():
                        if is_cte_document_type(
                            selected_row.get("tipo_documento")
                        ):
                            continue
                        business_date = normalized_business_date(
                            selected_row.get("pre_nota_em")
                        )
                        record_id = str(
                            selected_row.get("id") or ""
                        ).strip()
                        if record_id and business_date:
                            receipt_updates.append({
                                "id": record_id,
                                "data_recebimento": (
                                    business_date.isoformat()
                                ),
                            })

                    date_updated_count = 0
                    if SAVE_NF_HISTORY and db.configured():
                        if receipt_updates:
                            date_result = db.update_receipt_dates(
                                receipt_updates
                            )
                            _invalidate_process_cache()
                            _invalidate_pre_notes_cache()
                            date_updated_count = int(
                                date_result.get(
                                    "atualizados",
                                    0,
                                )
                            )
                    else:
                        update_by_id = {
                            item["id"]: item["data_recebimento"]
                            for item in receipt_updates
                        }
                        manifest = list(
                            st.session_state.get(
                                "current_test_manifest"
                            )
                            or []
                        )
                        for row in manifest:
                            row_id = str(
                                row.get("id")
                                or row.get("file_id")
                                or ""
                            )
                            if row_id in update_by_id:
                                row["pre_nota_em"] = (
                                    update_by_id[row_id]
                                )
                                row["data_chegada"] = (
                                    update_by_id[row_id]
                                )
                                date_updated_count += 1
                        st.session_state.current_test_manifest = (
                            manifest
                        )

                    if save_receipt_dates:
                        st.success(
                            f"{date_updated_count} data(s) de "
                            "recebimento salva(s)."
                        )
                        st.rerun()

                    if SAVE_NF_HISTORY and db.configured():
                        result = db.mark_sent(
                            selected_send_ids,
                            "",
                        )
                        _invalidate_process_cache()
                        updated_count = int(
                            result.get("atualizados", 0)
                        )
                    else:
                        now_sent = now_local().isoformat()
                        updated_count = 0
                        manifest = list(
                            st.session_state.get(
                                "current_test_manifest"
                            )
                            or []
                        )
                        selected_set = set(selected_send_ids)
                        for row in manifest:
                            row_id = str(
                                row.get("id")
                                or row.get("file_id")
                                or ""
                            )
                            if row_id in selected_set:
                                row["status"] = "ENVIADO"
                                row["enviado_em"] = now_sent
                                row["operador"] = None
                                updated_count += 1
                        st.session_state.current_test_manifest = (
                            manifest
                        )

                    # Só reiniciar quando TODOS os documentos deste lote
                    # tiverem envio confirmado, preservando envios parciais.
                    if updated_count == len(set(selected_send_ids)) == len(awaiting_send):
                        _reset_nf_session_flow()
                        set_flash(
                            "_flash_nf","success",
                            f"ENVIO FINALIZADO · {updated_count} documento(s) confirmado(s). "
                            "Fluxo reiniciado para as próximas pré-notas.",
                        )
                    else:
                        set_flash(
                            "_flash_nf","info",
                            f"{updated_count} documento(s) enviados. "
                            "Ainda há documentos aguardando confirmação.",
                        )
                    st.rerun()
                except Exception as exc:
                    action_name = (
                        "salvar as datas de recebimento"
                        if save_receipt_dates
                        else "confirmar o envio"
                    )
                    st.error(
                        f"Falha ao {action_name}: {exc}"
                    )

    st.markdown('<div class="topic-divider"></div>', unsafe_allow_html=True)
    section_band(
        "06 · PRAZO",
        "ACOMPANHAMENTO DE LANÇAMENTOS",
    )
    render_launch_tracking_panel(pending_records)




def _central_pre_notes_from_pack(pack: dict) -> pd.DataFrame:
    temp = central_data.source_raw_frame(pack, 0)
    if temp.shape[1] < 6:
        raise ValueError("MES PRÉ NOTAS precisa conter pelo menos as colunas A até F.")

    normalized = pd.DataFrame({
        "data_pre_nota": pd.to_datetime(
            temp.iloc[:, 0], errors="coerce", dayfirst=True
        ).dt.date,
        "recebedor": temp.iloc[:, 1].fillna("").astype(str).str.strip(),
        "numero_nf": temp.iloc[:, 2].map(normalized_nf),
        "fornecedor": temp.iloc[:, 3].fillna("").astype(str).str.strip(),
        "cnpj": temp.iloc[:, 4].map(digits_only),
        "status": temp.iloc[:, 5].fillna("").astype(str).str.strip(),
    })
    normalized["status_normalizado"] = normalized["status"].map(normalize_text)
    valid = normalized[
        normalized["status_normalizado"].eq("PRE-NOTA LANCADA")
        & normalized["numero_nf"].ne("")
        & normalized["fornecedor"].ne("")
        & normalized["data_pre_nota"].notna()
    ].copy()
    return (
        valid.sort_values(
            ["data_pre_nota", "numero_nf"],
            ascending=[False, True],
            na_position="last",
        )
        .drop_duplicates(
            ["data_pre_nota", "numero_nf", "fornecedor"],
            keep="last",
        )
        .drop(columns=["status_normalizado"], errors="ignore")
        .reset_index(drop=True)
    )


def _clean_mrp_nf_pack(
    pack: dict,
    reference_date_iso: str,
) -> tuple[pd.DataFrame, dict]:
    reference_date = date.fromisoformat(reference_date_iso)
    cutoff = reference_date - timedelta(days=29)
    raw_frame = central_data.source_raw_frame(pack, 0)
    sheet_names = central_data.source_sheet_names(pack)
    sheet_name = sheet_names[0] if sheet_names else ""
    if "SALDOS EM ESTOQUE" in normalize_text(sheet_name):
        raise ValueError(
            "ARQUIVO INCORRETO NA FONTE NF: a fonte normalizada contém "
            f"a aba '{sheet_name}' ({raw_frame.shape[1]} colunas), "
            "não o relatório de NFs STSUP01. "
            "Corrija a fonte no sistema de origem."
        )

    columns = [
        "data_pre_nota", "numero_nf", "fornecedor_codigo", "fornecedor",
        "cr", "desc_cr", "natureza", "produto", "descricao", "tes",
    ]
    rows = []
    total_raw = 0
    dropped_tes = 0
    dropped_date = 0
    invalid_date = 0

    for idx, row in enumerate(
        raw_frame.itertuples(index=False, name=None),
        start=1,
    ):
        if idx <= 2 or len(row) < 13:
            continue
        total_raw += 1

        tes = _stsup01_tes_cell(row)
        if re.fullmatch(r"\d{3}", tes):
            dropped_tes += 1
            continue

        parsed = _stsup01_operational_date(row[0])
        if pd.isna(parsed):
            invalid_date += 1
            continue

        op_date = parsed.date()
        if op_date < cutoff or op_date > reference_date:
            dropped_date += 1
            continue

        numero_nf = normalized_nf(row[3])
        produto = normalized_material_code(row[11])
        fornecedor_codigo = _supplier_code_norm(row[4])
        fornecedor = str(row[5] or "").strip()

        if not numero_nf or not produto or not fornecedor_codigo:
            continue

        rows.append({
            "data_pre_nota": op_date,
            "numero_nf": numero_nf,
            "fornecedor_codigo": fornecedor_codigo,
            "fornecedor": fornecedor,
            "cr": re.sub(r"\.0$", "", str(row[6] or "").strip()),
            "desc_cr": str(row[7] or "").strip(),
            "natureza": str(row[8] or "").strip(),
            "produto": produto,
            "descricao": str(row[12] or "").strip(),
            "tes": tes,
        })

    # Evita persistir uma fotografia MRP vazia após falha de interpretação.
    if total_raw and invalid_date and not rows and dropped_date == 0:
        raise ValueError(
            "STSUP01 com datas inválidas: o cálculo anterior foi preservado. "
            "Confirme o formato da coluna A."
        )
    base = pd.DataFrame(rows, columns=columns)
    stats = {
        "linhas_origem": total_raw,
        "linhas_30_dias_tes": len(base),
        "descartadas_tes": dropped_tes,
        "descartadas_data": dropped_date,
        "datas_invalidas": invalid_date,
        "inicio_periodo": cutoff,
        "fim_periodo": reference_date,
    }
    return base, stats


def _extract_launch_report_pack(pack: dict) -> pd.DataFrame:
    """Mesma regra de leitura para STSUP01 normalizado da Central SETTA."""
    raw_frame = central_data.source_raw_frame(pack, 0)
    if raw_frame.shape[1] < 13:
        raise ValueError("STSUP01 normalizado sem colunas mínimas de A até M.")
    rows = []
    digitacao = []
    for idx, row in enumerate(
        raw_frame.itertuples(index=False, name=None),
        start=1,
    ):
        if idx <= 2:
            continue
        nf = normalized_nf(row[3])
        if nf:
            parsed = _stsup01_operational_date(row[0])
            if pd.notna(parsed):
                digitacao.append(parsed.date())
            rows.append({
                "numero_nf": nf,
                "fornecedor_codigo": _supplier_code_norm(row[4]),
                "fornecedor": str(row[5] or "").strip(),
                "tes": _stsup01_tes_cell(row),
            })

    if not rows:
        return pd.DataFrame(
            columns=["numero_nf", "fornecedor_codigo", "fornecedor", "tes"]
        )
    frame = pd.DataFrame(rows)
    frame["_supplier_norm"] = frame["fornecedor"].map(supplier_validation_name)
    result = (
        frame.drop_duplicates(
            ["numero_nf", "fornecedor_codigo", "_supplier_norm", "tes"],
            keep="last",
        ).drop(columns="_supplier_norm").reset_index(drop=True)
    )
    result.attrs['sts_digitacao_max'] = max(digitacao).isoformat() if digitacao else None
    result.attrs['sts_digitacao_min'] = min(digitacao).isoformat() if digitacao else None
    return result


def _central_pre_notes_from_bytes(raw: bytes, name: str) -> pd.DataFrame:
    temp, _ = _read_uploaded_table_cached(raw, name, None, None)
    if temp.shape[1] < 6:
        raise ValueError("MES PRÉ NOTAS precisa conter pelo menos as colunas A até F.")

    normalized = pd.DataFrame({
        "data_pre_nota": pd.to_datetime(
            temp.iloc[:, 0], errors="coerce", dayfirst=True
        ).dt.date,
        "recebedor": temp.iloc[:, 1].fillna("").astype(str).str.strip(),
        "numero_nf": temp.iloc[:, 2].map(normalized_nf),
        "fornecedor": temp.iloc[:, 3].fillna("").astype(str).str.strip(),
        "cnpj": temp.iloc[:, 4].map(digits_only),
        "status": temp.iloc[:, 5].fillna("").astype(str).str.strip(),
    })
    normalized["status_normalizado"] = normalized["status"].map(normalize_text)
    valid = normalized[
        normalized["status_normalizado"].eq("PRE-NOTA LANCADA")
        & normalized["numero_nf"].ne("")
        & normalized["fornecedor"].ne("")
        & normalized["data_pre_nota"].notna()
    ].copy()
    return (
        valid.sort_values(
            ["data_pre_nota", "numero_nf"],
            ascending=[False, True],
            na_position="last",
        )
        .drop_duplicates(
            ["data_pre_nota", "numero_nf", "fornecedor"],
            keep="last",
        )
        .drop(columns=["status_normalizado"], errors="ignore")
        .reset_index(drop=True)
    )


def _sync_central_nfs_sources(force: bool = False) -> dict:
    if not SAVE_NF_HISTORY or not db.configured():
        return {"changed": False}

    bundle = central_data.load_bundle_state()
    sync_state = central_data.sync_state()
    changed = []
    errors = []
    unfiltered_source_pre_notes = None

    for source_key in ("mes_pre_notas", "nf"):
        meta = bundle.get(source_key) or {}
        if not bool(meta.get("available")):
            continue

        token = central_data.source_token(meta)
        if source_key == "nf":
            # Migração de regra: reavaliar a base já carregada mesmo sem novo
            # upload, corrigindo confirmações antigas que ignoravam TES.
            token = f"{token}|mrp_excel_date_serial_v3"
        previous = sync_state.get(source_key) or {}
        if (
            not force
            and str(previous.get("version_token") or "") == token
            and str(previous.get("status") or "").upper() == "ATUALIZADO"
        ):
            continue

        try:
            source, remote_meta = central_data.download_preferred_source(
                source_key, required_columns=31 if source_key == "nf" else 0
            )
            filename = str(
                remote_meta.get("last_file_name")
                or meta.get("last_file_name")
                or f"{source_key}.xlsx"
            )

            if source_key == "mes_pre_notas":
                if source.get("normalized"):
                    pre_valid = _central_pre_notes_from_pack(source["pack"])
                else:
                    pre_valid = _central_pre_notes_from_bytes(source["raw"], filename)
                # Preservar a fotografia de origem ANTES de ocultar exclusões:
                # NF removida do banco local não pode perder sua identidade.
                unfiltered_source_pre_notes = pre_valid.copy()
                pre_valid = _filter_excluded_nfs(pre_valid)
                st.session_state.pre_notes = pre_valid
                st.session_state.pre_notes_db_loaded = True
                persist_pre_notes_current(filename)
                rows_count = len(pre_valid)

            else:
                if source.get("tes_unavailable"):
                    st.session_state["_central_nf_tes_info"] = (
                        "A fonte normalizada não disponibilizou a coluna AE (TES) "
                        "e o Excel original não pôde ser recuperado. "
                        "As NFs serão mantidas sem confirmação de lançamento "
                        "até uma conferência com TES disponível."
                    )
                else:
                    st.session_state.pop("_central_nf_tes_info", None)
                if source.get("normalized"):
                    entries, nf_stats = _clean_mrp_nf_pack(
                        source["pack"],
                        now_local().date().isoformat(),
                    )
                    launch_report = _extract_launch_report_pack(source["pack"])
                else:
                    entries, nf_stats = _clean_mrp_nf_cached(
                        source["raw"],
                        filename,
                        now_local().date().isoformat(),
                    )
                    launch_report = _extract_launch_report_cached(source["raw"], filename)

                # Conferência de lançamentos independente de sucesso do cálculo
                # MRP: TES e fornecedor são validados diretamente no STSUP01.
                st.session_state["last_launch_reconciliation"] = (
                    reconcile_launch_report(launch_report)
                )

                api_payload = _load_materials_api_current_cached()
                if not bool(
                    api_payload.get("disponivel")
                    and isinstance(api_payload.get("carga"), dict)
                ):
                    raise RuntimeError("API DE MATERIAIS SEM CARGA ATIVA.")

                materials, mat_stats = _clean_mrp_materials_api_snapshot(api_payload)
                detail, summary, impact_stats = _build_mrp_impact(materials, entries)
                detail = _filter_excluded_nfs(detail)
                summary = _filter_excluded_nfs(summary)

                api_carga = api_payload.get("carga") or {}
                st.session_state.mrp_impact_detail = detail.copy()
                st.session_state.mrp_priority_summary = summary.copy()
                st.session_state.mrp_priority_stats = {
                    **mat_stats,
                    **nf_stats,
                    **impact_stats,
                    "sts_source_token": token,
                    "sts_digitacao_max": launch_report.attrs.get("sts_digitacao_max"),
                    "sts_digitacao_min": launch_report.attrs.get("sts_digitacao_min"),
                }
                st.session_state.mrp_priority_files = (
                    f"API Gestão de Entregas · carga {api_carga.get('carga_id') or '-'}",
                    filename,
                )
                st.session_state.mrp_db_loaded = True

                high = (
                    summary[
                        summary["prioridade"]
                        .fillna("")
                        .astype(str)
                        .str.upper()
                        .eq("ALTA")
                    ].copy()
                    if isinstance(summary, pd.DataFrame) and not summary.empty
                    else pd.DataFrame()
                )
                st.session_state.priority_date_nf_keys = set(
                    high.get("data_nf", pd.Series(dtype=str))
                    .dropna().astype(str).tolist()
                )
                st.session_state.priority_nf_numbers = set(
                    high.get("numero_nf", pd.Series(dtype=str))
                    .dropna().astype(str).tolist()
                )
                st.session_state.priority_nf_doc_keys = set()
                st.session_state.priority_nf_keys = set()

                persisted = persist_mrp_current()
                if not bool(persisted.get("ok", True)):
                    raise RuntimeError("SUPABASE NÃO CONFIRMOU A CARGA NF/MRP.")

                rows_count = len(entries)

                # Somente após tratar uma nova versão válida do STSUP01:
                # confirmar número + fornecedor + TES em todas as linhas.
                # Se a origem de pré-notas não puder ser consultada, manter
                # todas as exclusões ativas (nunca inferir por ausência).
                if (not source.get("tes_unavailable")
                        and _active_excluded_nf_numbers()):
                    try:
                        check_pre = unfiltered_source_pre_notes
                        if check_pre is None:
                            try:
                                pre_source, pre_meta = central_data.download_preferred_source(
                                    "mes_pre_notas", required_columns=0
                                )
                                if pre_source.get("normalized"):
                                    check_pre = _central_pre_notes_from_pack(
                                        pre_source["pack"]
                                    )
                                else:
                                    check_pre = _central_pre_notes_from_bytes(
                                        pre_source["raw"],
                                        str(pre_meta.get("last_file_name") or "MES PRE NOTAS.xlsx"),
                                    )
                            except Exception:
                                # Se o MES estiver indisponível, usa somente
                                # identidades historicamente capturadas.
                                check_pre = pd.DataFrame()
                        st.session_state["_nf_excluded_reconciliation"] = (
                            _reconcile_excluded_after_launch(
                                launch_report, check_pre
                            )
                        )
                    except Exception as _excluded_sync_exc:
                        # Uma falha na checagem opcional não pode apagar a exclusão,
                        # nem impedir a atualização fiscal convencional.
                        st.session_state["_nf_excluded_reconciliation"] = {
                            "restaurados": 0,
                            "pendente": True,
                        }

            central_data.commit_sync(
                source_key,
                token,
                meta.get("last_update_at"),
                rows_count,
                status="ATUALIZADO",
            )
            changed.append(source_key)

        except Exception as exc:
            errors.append(f"{source_key}: {exc}")
            try:
                central_data.commit_sync(
                    source_key,
                    token,
                    meta.get("last_update_at"),
                    0,
                    status="ERRO",
                    error_message=str(exc)[:1500],
                )
            except Exception:
                pass

    if changed:
        _invalidate_pre_notes_cache()
        _invalidate_mrp_cache()
        _refresh_missing_mrp_analysis()
        st.session_state.base_analysis_ready = True
        st.session_state.base_analysis_at = now_local().isoformat(timespec="seconds")
        st.session_state["_central_nfs_success"] = " · ".join(changed).upper()

    if errors:
        st.session_state["_central_nfs_error"] = " | ".join(errors)
    else:
        st.session_state.pop("_central_nfs_error", None)

    return {"changed": bool(changed), "sources": changed, "errors": errors}


def _sync_central_nfs_on_page_load() -> dict:
    """Sincroniza no carregamento real da sessão, nunca em cliques dos widgets.

    Streamlit executa o script a cada interação; o marcador da sessão evita
    repetir o tratamento pesado até um novo carregamento do navegador.
    A comparação de versões continua protegendo contra reprocessamentos iguais.
    """
    if st.session_state.get("_nf_central_page_loaded"):
        return {"checked": False}
    # Marcar antes de qualquer chamada de rede impede tentativas repetidas a
    # cada clique em uma sessão com erro de conexão.
    st.session_state["_nf_central_page_loaded"] = True
    try:
        # Cache compartilhado entre sessões pode estar obsoleto em um novo
        # carregamento, mesmo quando o estado da Central já consta atualizado.
        _invalidate_pre_notes_cache()
        _invalidate_mrp_cache()
        _invalidate_materials_status_cache()
        try:
            _load_materials_api_current_cached.clear()
        except Exception:
            pass

        with st.spinner("Conferindo versões e atualizando bases da Central SETTA..."):
            result = _sync_central_nfs_sources(force=False)
            # Se outra sessão já concluiu o processamento, o banco contém a
            # fotografia vigente; recuperá-la é obrigatório antes da análise.
            _ensure_operational_reference_data()
            result["materials"] = _sync_materials_mrp()
            if (
                st.session_state.get("pre_notes_db_loaded")
                and st.session_state.get("mrp_db_loaded")
                and not result.get("errors")
            ):
                if not result["materials"].get("recalculado"):
                    _refresh_missing_mrp_analysis()
                st.session_state.base_analysis_ready = True
                st.session_state.base_analysis_at = now_local().isoformat(
                    timespec="seconds"
                )
        st.session_state["_nf_last_auto_sync"] = result
        return result
    except Exception as exc:
        st.session_state["_central_nfs_error"] = (
            "FALHA NA SINCRONIZAÇÃO AUTOMÁTICA: " + str(exc)
        )
        return {"changed": False, "errors": [str(exc)]}


_force_central_sync = bool(st.session_state.pop("_force_central_nfs_sync", False))
if _force_central_sync:
    # Reprocessamento explícito continua disponível como contingência.
    try:
        with st.spinner("Reprocessando fontes da Central SETTA..."):
            _central_sync_result = _sync_central_nfs_sources(force=True)
            _invalidate_pre_notes_cache()
            _invalidate_mrp_cache()
            _invalidate_materials_status_cache()
            _load_materials_api_current_cached.clear()
            _ensure_operational_reference_data()
            _sync_materials_mrp()
        st.session_state["_nf_central_page_loaded"] = True
        if _central_sync_result.get("changed"):
            st.rerun()
    except Exception as _central_sync_exc:
        st.session_state["_central_nfs_error"] = str(_central_sync_exc)
else:
    _sync_central_nfs_on_page_load()


def _render_nfs_sources_status():
    section_band("01 · FONTES", "CENTRAL DE DADOS")
    try:
        bundle = central_data.load_bundle_state()
        states = central_data.sync_state()
    except Exception as exc:
        st.warning(f"CENTRAL INDISPONÍVEL: {exc}")
        bundle = {}
        states = {}

    api_status = _cached_materials_api_status() or {}
    available_id = _materials_load_id(api_status.get("carga_id"))
    applied_id = _materials_load_id(
        (st.session_state.get("mrp_priority_stats") or {}).get("carga_materiais_id")
    )
    api_available = bool(api_status.get("disponivel") and available_id)
    material_status = (
        "ATUALIZADO" if api_available and applied_id == available_id else
        "ANÁLISE PENDENTE" if api_available else "INDISPONÍVEL"
    )
    material_origin = (
        f"CARGA {applied_id} APLICADA" if material_status == "ATUALIZADO" else
        f"CARGA {available_id} NA API · ANÁLISE {applied_id or '—'}" if api_available else
        "API GESTÃO DE ENTREGAS"
    )

    cards = [
        (
            "MATERIAIS",
            material_status,
            material_origin,
            str(api_status.get("ultima_verificacao_em") or api_status.get("ativada_em") or ""),
        ),
        (
            "MES PRÉ NOTAS",
            str((states.get("mes_pre_notas") or {}).get("status") or "AGUARDANDO").upper(),
            f"V{int((bundle.get('mes_pre_notas') or {}).get('version') or 0)}",
            str((states.get("mes_pre_notas") or {}).get("synced_at") or (bundle.get("mes_pre_notas") or {}).get("last_update_at") or ""),
        ),
        (
            "NF",
            str((states.get("nf") or {}).get("status") or "AGUARDANDO").upper(),
            f"V{int((bundle.get('nf') or {}).get('version') or 0)}",
            str((states.get("nf") or {}).get("synced_at") or (bundle.get("nf") or {}).get("last_update_at") or ""),
        ),
    ]

    cols = st.columns(3)
    for col, (name, status, origin, when) in zip(cols, cards):
        col.markdown(
            f"""<div class="kpi-card">
                <div class="kpi-label">{name}</div>
                <div class="kpi-value" style="font-size:1rem">{status}</div>
                <div class="kpi-delta">{origin} · {central_data.format_dt(when)}</div>
            </div>""",
            unsafe_allow_html=True,
        )

    if st.session_state.get("_central_nfs_success"):
        st.success("FONTES ATUALIZADAS · " + str(st.session_state.pop("_central_nfs_success")))
    if st.session_state.get("_central_nfs_error"):
        st.warning(str(st.session_state.get("_central_nfs_error")))
    if st.session_state.get("_central_nf_tes_info"):
        st.info(st.session_state["_central_nf_tes_info"])
    if st.session_state.get("_central_materials_warning"):
        st.warning(st.session_state["_central_materials_warning"])

    if st.button(
        "REPROCESSAR FONTES",
        use_container_width=True,
        key="force_central_nfs_reprocess",
    ):
        st.session_state["_force_central_nfs_sync"] = True
        st.rerun()


# SETTA UI — shell canônico compartilhado com os demais apps operacionais.
# É emitido após os estilos legados para prevalecer sobre eles.
setta_shell.render_shell(
    st,
    SETTA_UI_CONFIG,
    sidebar_open=_setta_sidebar_is_open(),
)

_NF_NAV_PAGES = ["Dashboard"]
if ENABLE_PENDING_REPORT:
    _NF_NAV_PAGES.append("Pendências")
_NF_NAV_PAGES.append("Impressão Avulsa")
_NF_NAV_PAGES.append("Configurações")


@st.cache_data(show_spinner=False, ttl=30, max_entries=2)
def _cached_nf_sidebar_central_state():
    try:
        return central_data.load_bundle_state(), central_data.sync_state()
    except Exception:
        return {}, {}


# Nova sessão: o estado do menu lateral não deve herdar versões de outra
# sessão pelo cache compartilhado do Streamlit.
if (
    st.session_state.get("_nf_central_page_loaded")
    and not st.session_state.get("_nf_sidebar_sync_cache_refreshed")
):
    try:
        _cached_nf_sidebar_central_state.clear()
    except Exception:
        pass
    st.session_state["_nf_sidebar_sync_cache_refreshed"] = True


def _set_nf_page(target: str) -> None:
    if target in _NF_NAV_PAGES:
        st.session_state["_nf_sidebar_page"] = target
        _setta_close_sidebar()


def _current_nf_page() -> str:
    value = str(st.session_state.get("_nf_sidebar_page") or "Dashboard")
    # Ao atualizar o app, mantém a página aberta nas sessões anteriores.
    if value == "Geração de Arquivos":
        value = "Impressão Avulsa"
        st.session_state["_nf_sidebar_page"] = value
    if value == "Biblioteca XML":
        # Migra sessões abertas na antiga página para Configurações, sem
        # perder o acesso privado ao acervo, mas fora do menu principal.
        value = "Configurações"
        st.session_state["_nf_sidebar_page"] = value
        st.session_state["nf_xml_settings_open"] = True
    if value not in _NF_NAV_PAGES:
        value = "Dashboard"
        st.session_state["_nf_sidebar_page"] = value
    return value


_control_docs_label = str(
    cfg.get("control_docs_label") or DEFAULT["control_docs_label"]
).strip()

def _nf_sidebar_label(_page: str) -> str:
    return (
        _control_docs_label.upper()
        if _page == "Pendências"
        else str(_page).upper()
    )

page = _current_nf_page()

with st.sidebar:
    st.markdown(
        (
            '<div class="sidebar-brand">'
            f'<div class="sidebar-brand-title">{cfg["sidebar_title"]}</div>'
            f'<div class="sidebar-brand-sub">{cfg["sidebar_subtitle"]}</div>'
            '</div>'
            '<div class="sidebar-section-label">NAVEGAÇÃO</div>'
        ),
        unsafe_allow_html=True,
    )

    for _nav_index, _nav_page in enumerate(_NF_NAV_PAGES):
        st.button(
            _nf_sidebar_label(_nav_page),
            key=f"setta_nav_{_nav_index}",
            type="primary" if _nav_page == page else "secondary",
            use_container_width=True,
            on_click=_set_nf_page,
            args=(_nav_page,),
        )

    _status_bundle, _status_states = _cached_nf_sidebar_central_state()
    try:
        _status_materials = _cached_materials_api_status() or {}
    except Exception:
        _status_materials = {}

    _status_documents = [
        {
            "ok": bool(_status_materials.get("disponivel")),
            "error": not bool(_status_materials.get("disponivel")),
            "when": (
                _status_materials.get("ultima_verificacao_em")
                or _status_materials.get("ativada_em")
                or ""
            ),
        },
    ]
    for _source_key in ("mes_pre_notas", "nf"):
        _meta = _status_bundle.get(_source_key) or {}
        _state = _status_states.get(_source_key) or {}
        _state_status = str(_state.get("status") or "").upper()
        _status_documents.append(
            {
                "ok": bool(_meta.get("available")) and _state_status == "ATUALIZADO",
                "error": _state_status == "ERRO",
                "when": _state.get("synced_at") or _meta.get("last_update_at") or "",
            }
        )

    _sidebar_docs_total = len(_status_documents)
    _sidebar_docs_ok = sum(1 for _doc in _status_documents if _doc["ok"])
    _sidebar_has_error = any(bool(_doc["error"]) for _doc in _status_documents)

    _sidebar_latest = None
    for _doc in _status_documents:
        _raw_when = str(_doc.get("when") or "").strip()
        if not _raw_when:
            continue
        _stamp = pd.to_datetime(_raw_when, errors="coerce", utc=True)
        if pd.isna(_stamp):
            continue
        if _sidebar_latest is None or _stamp > _sidebar_latest:
            _sidebar_latest = _stamp

    _sidebar_last_update = (
        central_data.format_dt(_sidebar_latest.isoformat())
        if _sidebar_latest is not None
        else "—"
    )

    if _sidebar_has_error:
        _sidebar_value = "ERRO"
        _sidebar_status_class = "status-error"
    elif _sidebar_docs_ok == _sidebar_docs_total:
        _sidebar_value = "ATUALIZADO"
        _sidebar_status_class = "status-ok"
    else:
        _sidebar_value = "ATENÇÃO"
        _sidebar_status_class = "status-warning"

    st.markdown(
        '<div class="sidebar-divider"></div>'
        '<div class="sidebar-section-label">STATUS GERAL</div>',
        unsafe_allow_html=True,
    )
    st.markdown(
        (
            '<div class="sidebar-status-card">'
            '<div class="sidebar-status-name">CONTROLE DE NFs</div>'
            f'<div class="sidebar-status-value {_sidebar_status_class}">{_sidebar_value}</div>'
            '<div class="sidebar-status-meta">'
            f'<div>ÚLTIMA ATUALIZAÇÃO: {_sidebar_last_update}</div>'
            f'<div>QNT DE DOCUMENTOS: {_sidebar_docs_ok}/{_sidebar_docs_total}</div>'
            '</div>'
            '</div>'
        ),
        unsafe_allow_html=True,
    )


if page in {"Pendências", "Impressão Avulsa"}:
    try:
        _ensure_operational_reference_data()
    except Exception as exc:
        st.session_state.db_sync_error = str(exc)

# SETTA UI — botão próprio de abrir/fechar menu.
with st.container(key="setta_top_controls"):
    st.button(
        "☰",
        key="setta_drawer_toggle",
        help="Abrir/fechar menu",
        use_container_width=True,
        on_click=_setta_toggle_sidebar,
    )

st.markdown(f'<div class="setta-logo-card">{logo_html()}</div>', unsafe_allow_html=True)
st.markdown(
    f'<h1 class="app-title">{cfg["title"]} | SETTA</h1>',
    unsafe_allow_html=True,
)
st.markdown(
    f'<p class="app-sub">{cfg["subtitle"]}</p>',
    unsafe_allow_html=True,
)


if page == "Dashboard":
    st.markdown('<div class="section-title">DASHBOARD OPERACIONAL</div>', unsafe_allow_html=True)
    section_band(
        "01 · VISÃO GERAL",
        "INDICADORES DO FLUXO",
    )
    if not SAVE_NF_HISTORY:
        records = pd.DataFrame(st.session_state.get("current_test_manifest") or [])
        st.caption("Modo de testes: Dashboard considera somente a carga atual e ignora o histórico do banco.")
    elif db.configured():
        try:
            records = pd.DataFrame(_cached_db_process_records())
        except Exception as exc:
            st.error(f"Não foi possível consultar o histórico: {exc}")
            records = pd.DataFrame(st.session_state.history)
    else:
        records = pd.DataFrame(st.session_state.history)

    records = enrich_cte_records_with_nf_data(records)

    # O histórico é imutável e independe dos filtros da consulta.
    # O trigger do Supabase grava as ocorrências na atualização do STSUP01.
    _prazo_history = {}
    _prazo_history_dias = {}
    _prazo_history_ok = True
    if SAVE_NF_HISTORY and db.configured():
        try:
            _prazo_history_rows = db.list_nf_prazo_atrasos()
            _prazo_history = indexar_historico_ocorrencias(_prazo_history_rows)
            _prazo_history_dias = indexar_dias_atraso_comprovados(_prazo_history_rows)
        except Exception:
            _prazo_history_ok = False
            st.warning(
                "Não foi possível consultar o histórico de atrasos. "
                "O indicador atual permanece disponível."
            )

    if records.empty:
        records = pd.DataFrame(columns=[
            "id", "processado_em", "tipo_documento", "numero_nf", "numero_cte",
            "fornecedor_padrao", "transportadora", "nfs_vinculadas", "empresa_sigla",
            "natureza", "vencimento", "pre_nota_status", "pre_nota_em",
            "prioridade_mrp", "status", "recebido_em", "pdf_criado_em",
            "enviado_em", "lancado_em", "lancamento_verificado_em",
            "arquivo_final"
        ])

    # Timestamps do banco são gravados em UTC. Converte os eventos operacionais
    # para o horário local de Patos de Minas/São Paulo antes de exibir.
    for col in [
        "recebido_em",
        "pdf_criado_em",
        "enviado_em",
        "processado_em",
        "lancado_em",
        "lancamento_verificado_em",
    ]:
        if col in records.columns:
            records[col] = (
                pd.to_datetime(records[col], errors="coerce", utc=True)
                .dt.tz_convert(TZ)
                .dt.tz_localize(None)
            )
    # pre_nota_em representa uma data de negócio, não um instante UTC.
    if "pre_nota_em" in records.columns:
        records["pre_nota_em"] = pd.to_datetime(
            records["pre_nota_em"],
            errors="coerce",
        )

    # O Dashboard é somente consulta. A grade operacional exibe apenas NFs
    # cujo envio já foi confirmado na tela de Pré-notas.
    finalized_records = records.copy()
    if not finalized_records.empty:
        status_final = (
            finalized_records.get("status", pd.Series("", index=finalized_records.index))
            .fillna("")
            .astype(str)
            .str.upper()
            .eq("ENVIADO")
        )
        sent_at = finalized_records.get(
            "enviado_em",
            pd.Series(pd.NaT, index=finalized_records.index),
        ).notna()
        finalized_records = finalized_records[status_final | sent_at].copy()

    if "tipo_documento" not in records.columns:
        records["tipo_documento"] = "NF-e"

    is_cte = (
        records["tipo_documento"]
        .fillna("NF-e")
        .map(is_cte_document_type)
    )
    nf_records = records[~is_cte].copy()
    cte_records = records[is_cte].copy()

    nf_received = int(
        nf_records.get(
            "recebido_em",
            pd.Series(pd.NaT, index=nf_records.index),
        ).notna().sum()
    )
    cte_received = int(
        cte_records.get(
            "recebido_em",
            pd.Series(pd.NaT, index=cte_records.index),
        ).notna().sum()
    )
    nf_completed_status = (
        nf_records.get("status", pd.Series("", index=nf_records.index))
        .fillna("")
        .astype(str)
        .str.upper()
        .isin({"REALIZADO", "ENVIADO", "PDF CRIADO"})
    )
    linked_pre_note = nf_records.get(
        "pre_nota_em",
        pd.Series(pd.NaT, index=nf_records.index),
    ).notna()
    pre_done = int((nf_completed_status & linked_pre_note).sum())
    created = int(
        records.get(
            "pdf_criado_em",
            pd.Series(pd.NaT, index=records.index),
        ).notna().sum()
    )
    nf_sent = int(
        nf_records.get(
            "enviado_em",
            pd.Series(pd.NaT, index=nf_records.index),
        ).notna().sum()
    )
    cte_sent = int(
        cte_records.get(
            "enviado_em",
            pd.Series(pd.NaT, index=cte_records.index),
        ).notna().sum()
    )

    # Calcula os vencimentos antes dos cartões: todos ficam juntos no bloco
    # 01 · INDICADORES DO FLUXO, e não mais em DOCUMENTOS FINALIZADOS.
    # O Dashboard já converteu UTC para horário local SEM timezone.
    # Reintroduzir TZ preserva o instante ao reutilizar a mesma regra de
    # acompanhamento da tela operacional; evita diferença de três horas.
    _overdue_count = 0
    _cobraveis_count = 0
    _segunda_dashboard = _nf_segunda_conferencia_visual()
    if not finalized_records.empty:
        _tracking_source = finalized_records.copy()
        for _tracking_col in (
            "enviado_em", "lancado_em", "lancamento_verificado_em",
        ):
            if _tracking_col in _tracking_source.columns:
                _tracking_source[_tracking_col] = (
                    pd.to_datetime(
                        _tracking_source[_tracking_col], errors="coerce",
                    ).dt.tz_localize(TZ)
                )
        _tracking_status = launch_tracking_frame(_tracking_source)
        if not _tracking_status.empty:
            _overdue_count = int(
                _tracking_status["situacao_lancamento"]
                .eq("ATRASADO - COBRAR LANÇAMENTO").sum()
            )
            _cobranca_visual = aplicar_segunda_conferencia(
                _tracking_status, "situacao_lancamento", _segunda_dashboard,
            )
            _cobraveis_count = int(
                _cobranca_visual["situacao_lancamento"]
                .eq("ATRASADO - COBRAR LANÇAMENTO").sum()
            )

    kpis = [
        ("NFs RECEBIDAS", nf_received, "VINCULADAS", "#2563eb", "#dbeafe", False),
        ("CT-es VINCULADOS", cte_received, "NO CONTROLE", "#7c3aed", "#ede9fe", False),
        ("PRÉ-NOTAS REALIZADAS", pre_done, "CONCLUÍDAS", "#d97706", "#ffedd5", False),
        ("ARQUIVOS CRIADOS", created, "DANFE + DACTE", "#0891b2", "#cffafe", False),
    ]
    # Componentes estáticos de CSS grid: o Streamlit não precisa remontar
    # colunas com largura intrínseca quando a sidebar ocupa mais espaço.
    _nf_card_html = []
    for label, value, delta, accent, soft, selected in kpis:
        selected_class = " selected" if selected else ""
        _nf_card_html.append(
            f'<div class="kpi-card{selected_class}" style="--accent:{accent};--accent-soft:{soft}">'
            f'<div class="kpi-header"><span class="kpi-dot"></span><span class="kpi-label">{label}</span></div>'
            f'<div class="kpi-value">{value}</div><div class="kpi-delta">{delta}</div></div>'
        )
    st.markdown(
        '<div class="nf-kpi-grid">' + "".join(_nf_card_html) + '</div>',
        unsafe_allow_html=True,
    )

    sent_cards = [
        ("NFs ENVIADAS", nf_sent, "CONFIRMADAS", "#16a34a", "#dcfce7"),
        ("CT-es ENVIADOS", cte_sent, "CONFIRMADOS", "#15803d", "#dcfce7"),
    ]
    _nf_sent_html = [
        f'<div class="kpi-card" style="--accent:{accent};--accent-soft:{soft}">'
        f'<div class="kpi-header"><span class="kpi-dot"></span><span class="kpi-label">{label}</span></div>'
        f'<div class="kpi-value">{value}</div><div class="kpi-delta">{delta}</div></div>'
        for label, value, delta, accent, soft in sent_cards
    ]
    st.markdown(
        '<div class="nf-kpi-grid nf-kpi-sent">' + "".join(_nf_sent_html)
        + cartoes_prazo_html(
            _overdue_count,
            len(_prazo_history) if _prazo_history_ok else "—",
            apenas_cartoes=True,
            cobraveis=_cobraveis_count,
        )
        + '</div>',
        unsafe_allow_html=True,
    )

    if _overdue_count:
        _mes_confirmadas = sum(
            r.get("status") == "NOTA_LANCADA_MES"
            for r in _segunda_dashboard.get("resultados") or []
        )
        st.caption(
            f"{_overdue_count} pendência(s) fiscal(is) · "
            f"{_cobraveis_count} elegível(is) após dupla conferência · "
            f"{_mes_confirmadas} com lançamento indicado no MES. "
            "O status e o histórico fiscal do STSUP01 são preservados."
        )
        if _segunda_dashboard.get("status") != "OK":
            st.warning(
                "COBRANÇA BLOQUEADA · "
                + str(_segunda_dashboard.get("status") or "CONFERÊNCIA DAS FONTES INDISPONÍVEL")
                .replace("_", " ")
            )

    st.markdown('<div class="topic-divider"></div>', unsafe_allow_html=True)
    section_band(
        "02 · DOCUMENTOS",
        "DOCUMENTOS FINALIZADOS",
        "ACOMPANHAMENTO DE LANÇAMENTOS INTEGRADO À MESMA TABELA",
    )
    if not db.configured():
        st.caption("SUPABASE NÃO CONECTADO.")

    if finalized_records.empty:
        st.caption("NENHUM DOCUMENTO FINALIZADO.")
    else:
        finalized_records["parte"] = finalized_records.apply(
            lambda row: (
                str(row.get("transportadora") or "").strip()
                if is_cte_document_type(row.get("tipo_documento"))
                else str(row.get("fornecedor_padrao") or "").strip()
            ),
            axis=1,
        )
        finalized_records["documento"] = finalized_records.apply(
            lambda row: (
                str(row.get("numero_cte") or "").strip()
                if is_cte_document_type(row.get("tipo_documento"))
                else normalized_nf(row.get("numero_nf"))
            ),
            axis=1,
        )

        # O acompanhamento de lançamento passa a ser uma coluna da própria
        # grade de documentos finalizados, eliminando a segunda tabela.
        _sent = pd.to_datetime(
            finalized_records.get(
                "enviado_em",
                pd.Series(pd.NaT, index=finalized_records.index),
            ),
            errors="coerce",
        )
        _launched = pd.to_datetime(
            finalized_records.get(
                "lancado_em",
                pd.Series(pd.NaT, index=finalized_records.index),
            ),
            errors="coerce",
        )
        _checked = pd.to_datetime(
            finalized_records.get(
                "lancamento_verificado_em",
                pd.Series(pd.NaT, index=finalized_records.index),
            ),
            errors="coerce",
        )
        # Somente a janela de INÍCIO limita o horário; as noites de dias
        # úteis contam integralmente. Sábados e domingos não contam.
        _eligible_final = finalized_records.apply(
            lambda r: acompanha_lancamento(
                r.get("tipo_documento", "NF-e"), r.get("natureza", "")
            ), axis=1,
        )
        _deadline = _sent.map(
            lambda dt: (
                pd.Timestamp(prazo_lancamento(dt.to_pydatetime()).replace(tzinfo=None))
                if pd.notna(dt) else pd.NaT
            )
        )
        _start = _sent.map(
            lambda dt: (
                pd.Timestamp(inicio_valido_envio(dt.to_pydatetime()).replace(tzinfo=None))
                if pd.notna(dt) else pd.NaT
            )
        )
        _now = pd.Timestamp(now_local().replace(tzinfo=None))
        _review = finalized_records.get(
            "lancamento_conferencia_pendente",
            pd.Series(False, index=finalized_records.index),
        ).fillna(False).eq(True)

        _launch_status = []
        for idx in finalized_records.index:
            if not bool(_eligible_final.loc[idx]):
                _launch_status.append("NÃO SE APLICA")
            elif pd.isna(_sent.loc[idx]):
                _launch_status.append("SEM REGISTRO DE ENVIO")
            elif pd.notna(_launched.loc[idx]):
                _launch_status.append("LANÇAMENTO CONFIRMADO")
            elif bool(_review.loc[idx]):
                _launch_status.append("CONFERIR FORNECEDOR")
            elif pd.notna(_checked.loc[idx]) and _checked.loc[idx] > _deadline.loc[idx]:
                _launch_status.append("ATRASADO - COBRAR LANÇAMENTO")
            elif pd.notna(_deadline.loc[idx]) and _now > _deadline.loc[idx]:
                _launch_status.append("AGUARDANDO NOVO RELATÓRIO")
            elif pd.notna(_checked.loc[idx]):
                _launch_status.append("AGUARDANDO LANÇAMENTO")
            else:
                _launch_status.append("DENTRO DO PRAZO")

        finalized_records["acompanhamento_lancamento"] = _launch_status
        finalized_records["inicio_prazo_lancamento"] = _start
        finalized_records["prazo_lancamento"] = _deadline
        finalized_records["dias_atraso_lancamento"] = [
            dias_atraso_uteis(dt.to_pydatetime(), _now.to_pydatetime())
            if pd.notna(dt) and status in (
                "ATRASADO - COBRAR LANÇAMENTO", "AGUARDANDO NOVO RELATÓRIO",
            ) else 0
            for dt, status in zip(_deadline, _launch_status)
        ]
        # A situação de cobrança é visual: os dias/pendência e histórico
        # fiscais continuam sendo calculados antes da segunda conferência.
        finalized_records = aplicar_segunda_conferencia(
            finalized_records, "acompanhamento_lancamento", _segunda_dashboard,
        )

        # O histórico segue na grade e no Excel; seus cartões estão no bloco
        # 01 · INDICADORES DO FLUXO com os demais indicadores operacionais.
        finalized_records = aplicar_historico_na_consulta(
            finalized_records, _prazo_history, TZ, _prazo_history_ok,
            dias_comprovados=_prazo_history_dias,
        )

        # O menu lateral também provoca rerun no Streamlit. Apenas o botão
        # APLICAR FILTROS pode atualizar a consulta; navegação e abertura de
        # menu não alteram silenciosamente o resultado anterior.
        _dashboard_defaults = {
            "tipo": "TODOS", "empresa": "TODAS",
            "acompanhamento": "TODOS", "pesquisa": "",
        }
        if st.session_state.pop("_nf_dashboard_clear_filters", False):
            for _key, _value in (
                ("nf_dash_type", "TODOS"),
                ("nf_dash_company", "TODAS"),
                ("nf_dash_followup", "TODOS"),
                ("nf_dash_search", ""),
            ):
                st.session_state[_key] = _value
            st.session_state["nf_dash_applied"] = dict(_dashboard_defaults)
        if "nf_dash_applied" not in st.session_state:
            st.session_state["nf_dash_applied"] = {
                "tipo": str(st.session_state.get("nf_dash_type") or "TODOS"),
                "empresa": str(st.session_state.get("nf_dash_company") or "TODAS"),
                "acompanhamento": str(st.session_state.get("nf_dash_followup") or "TODOS"),
                "pesquisa": str(st.session_state.get("nf_dash_search") or ""),
            }

        st.markdown("#### FILTROS DE DOCUMENTOS ENVIADOS")
        _types = sorted({
            str(v) for v in finalized_records.get(
                "tipo_documento", pd.Series(dtype=str)
            ).dropna() if str(v).strip()
        })
        _companies = sorted({
            str(v) for v in finalized_records.get(
                "empresa_sigla", pd.Series(dtype=str)
            ).dropna() if str(v).strip()
        })
        _followups = sorted({
            str(v) for v in finalized_records.get(
                "acompanhamento_lancamento", pd.Series(dtype=str)
            ).dropna() if str(v).strip()
        })
        # Duas colunas por linha, com busca em largura própria: ao abrir o
        # menu SETTA nenhuma caixa disputa espaço com mais três controles.
        with st.form("nf_dashboard_filters_form", clear_on_submit=False):
            f1, f2 = st.columns(2, gap="medium")
            dash_type = f1.selectbox(
                "TIPO", ["TODOS"] + _types, key="nf_dash_type",
            )
            dash_company = f2.selectbox(
                "EMPRESA", ["TODAS"] + _companies, key="nf_dash_company",
            )
            f3, f4 = st.columns([1, 2], gap="medium")
            dash_followup = f3.selectbox(
                "ACOMPANHAMENTO", ["TODOS"] + _followups,
                key="nf_dash_followup",
            )
            dash_search = f4.text_input(
                "NF / CT-e / FORNECEDOR", key="nf_dash_search",
            )
            find_col, clear_col = st.columns([3, 1], gap="medium")
            apply_filters = find_col.form_submit_button(
                "APLICAR FILTROS", type="primary", use_container_width=True,
            )
            clear_filters = clear_col.form_submit_button(
                "LIMPAR", use_container_width=True,
            )
        if clear_filters:
            st.session_state["_nf_dashboard_clear_filters"] = True
            st.rerun()
        if apply_filters:
            st.session_state["nf_dash_applied"] = {
                "tipo": dash_type, "empresa": dash_company,
                "acompanhamento": dash_followup, "pesquisa": dash_search,
            }

        _active_filters = dict(st.session_state.get("nf_dash_applied") or _dashboard_defaults)
        view = finalized_records.copy()
        if _active_filters["tipo"] != "TODOS":
            view = view[
                view["tipo_documento"].fillna("").astype(str).eq(_active_filters["tipo"])
            ]
        if _active_filters["empresa"] != "TODAS":
            view = view[
                view["empresa_sigla"].fillna("").astype(str).eq(_active_filters["empresa"])
            ]
        if _active_filters["acompanhamento"] != "TODOS":
            view = view[
                view["acompanhamento_lancamento"].fillna("").astype(str).eq(
                    _active_filters["acompanhamento"]
                )
            ]
        if _active_filters["pesquisa"].strip():
            _needle = _active_filters["pesquisa"].strip()
            _mask = (
                view["documento"].fillna("").astype(str).str.contains(
                    _needle, case=False, regex=False
                )
                | view["parte"].fillna("").astype(str).str.contains(
                    _needle, case=False, regex=False
                )
            )
            view = view.loc[_mask].copy()
        st.caption(f"EXIBINDO {len(view)} DE {len(finalized_records)} DOCUMENTO(S) ENVIADO(S)")
        display_cols = [
            x for x in [
                "id",
                "tipo_documento",
                "documento",
                "parte",
                "nfs_vinculadas",
                "empresa_sigla",
                "natureza",
                "vencimento",
                "prioridade_mrp",
                "origem_dados",
                "pdf_criado_em",
                "enviado_em",
                "acompanhamento_lancamento",
                "dias_atraso_lancamento",
                "historico_atraso_24h",
                "primeiro_atraso_em",
                "lancado_em",
                "arquivo_final",
            ]
            if x in view.columns
        ]
        table = view[display_cols].copy().reset_index(drop=True)

        for _dt_col in [
            "pdf_criado_em",
            "enviado_em",
            "inicio_prazo_lancamento",
            "prazo_lancamento",
            "lancado_em",
            "lancamento_verificado_em",
        ]:
            if _dt_col in table.columns:
                _parsed = pd.to_datetime(table[_dt_col], errors="coerce")
                table[_dt_col] = _parsed.dt.strftime("%d/%m/%Y %H:%M")
        if "vencimento" in table.columns:
            _due = pd.to_datetime(table["vencimento"], errors="coerce")
            table["vencimento"] = _due.dt.strftime("%d/%m/%Y")
        if "prioridade_mrp" in table.columns:
            table["prioridade_mrp"] = table["prioridade_mrp"].fillna(False).map(
                {True: "SIM", False: "NÃO"}
            )

        table = table.fillna("NÃO INFORMADO").replace("", "NÃO INFORMADO")

        _setta_dataframe(
            table.drop(columns=["id"], errors="ignore"),
            use_container_width=True,
            hide_index=True,
            height=380,
            column_config={
                "tipo_documento": "TIPO",
                "documento": "NF / CT-e",
                "parte": st.column_config.TextColumn(
                    "FORNECEDOR / TRANSPORTADORA",
                    width="large",
                ),
                "nfs_vinculadas": st.column_config.TextColumn(
                    "NFs VINCULADAS",
                    width="medium",
                ),
                "empresa_sigla": "EMPRESA",
                "natureza": st.column_config.TextColumn(
                    "NATUREZA",
                    width="medium",
                ),
                "vencimento": "VENCIMENTO",
                "prioridade_mrp": "PRIORIDADE",
                "origem_dados": st.column_config.TextColumn(
                    "ORIGEM", help="Indica se o PDF veio do fluxo principal ou da impressão avulsa."
                ),
                "pdf_criado_em": "PDF CRIADO EM",
                "enviado_em": "ENVIADO EM",
                "inicio_prazo_lancamento": "INÍCIO CONSIDERADO",
                "prazo_lancamento": "PRAZO 24H",
                "acompanhamento_lancamento": st.column_config.TextColumn(
                    "ACOMPANHAMENTO",
                    width="large",
                ),
                "dias_atraso_lancamento": st.column_config.NumberColumn(
                    "DIAS DE ATRASO", format="%d",
                    help="Notas abertas: atraso até agora. Notas já lançadas: mínimo de dias comprovado na primeira conferência vencida do STSUP01. Exclui sábados e domingos.",
                ),
                "historico_atraso_24h": "JÁ TEVE ATRASO 24H",
                "primeiro_atraso_em": "PRIMEIRO ATRASO EM",
                "lancado_em": "LANÇAMENTO CONFIRMADO",
                "arquivo_final": st.column_config.TextColumn(
                    "ARQUIVO",
                    width="large",
                ),
            },
        )

        export_view = table.drop(columns=["id"], errors="ignore")
        try:
            export_payload = excel_bytes(export_view, "Controle NFs")
        except Exception as exc:
            st.warning(
                "O Dashboard continua disponível, mas a exportação para Excel "
                f"não pôde ser preparada: {exc}"
            )
        else:
            st.download_button(
                "Exportar consulta para Excel",
                export_payload,
                file_name=f"controle_documentos_{now_local():%d%m%Y}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
                on_click="ignore",
            )

        finalized_delete_options = {}
        for _, row in view.iterrows():
            record_id = str(
                row.get("id")
                or row.get("file_id")
                or ""
            ).strip()
            if not record_id:
                continue
            doc_type = str(
                row.get("tipo_documento") or "NF-e"
            ).strip()
            doc_number = (
                str(row.get("numero_cte") or "").strip()
                if is_cte_document_type(doc_type)
                else normalized_nf(row.get("numero_nf"))
            )
            party = (
                str(row.get("transportadora") or "").strip()
                if is_cte_document_type(doc_type)
                else str(row.get("fornecedor_padrao") or "").strip()
            )
            label = (
                f"{doc_type} {doc_number} — {party} "
                f"[{record_id[-6:]}]"
            )
            finalized_delete_options[label] = record_id

        if finalized_delete_options:
            with st.expander(
                "Excluir registros finalizados",
                expanded=False,
            ):
                st.warning(
                    "A exclusão remove o registro do histórico do aplicativo. "
                    "Use somente quando o documento realmente não deve permanecer no controle."
                )
                finalized_delete_labels = st.multiselect(
                    "Registros para excluir",
                    options=list(finalized_delete_options.keys()),
                    key="finalized_records_to_delete",
                )
                if st.button(
                    "EXCLUIR REGISTROS FINALIZADOS SELECIONADOS",
                    use_container_width=True,
                    disabled=not bool(finalized_delete_labels),
                    key="delete_finalized_records",
                ):
                    selected_ids = [
                        finalized_delete_options[label]
                        for label in finalized_delete_labels
                        if label in finalized_delete_options
                    ]
                    try:
                        if SAVE_NF_HISTORY and db.configured():
                            result = db.delete_process_records(
                                selected_ids
                            )
                            _invalidate_process_cache()
                            deleted_count = int(
                                result.get("excluidos", 0)
                            )
                        else:
                            selected_set = set(selected_ids)
                            manifest = list(
                                st.session_state.get(
                                    "current_test_manifest"
                                )
                                or []
                            )
                            before = len(manifest)
                            manifest = [
                                row
                                for row in manifest
                                if str(
                                    row.get("id")
                                    or row.get("file_id")
                                    or ""
                                )
                                not in selected_set
                            ]
                            st.session_state.current_test_manifest = (
                                manifest
                            )
                            deleted_count = before - len(manifest)

                        st.success(
                            f"{deleted_count} registro(s) finalizado(s) "
                            "excluído(s)."
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(
                            f"Falha ao excluir os registros: {exc}"
                        )



elif page == "Pendências":
    _control_docs_title = str(cfg.get("control_docs_label") or DEFAULT["control_docs_label"]).strip()
    st.markdown(
        f'<div class="section-title">{_control_docs_title.upper()}</div>',
        unsafe_allow_html=True,
    )
    show_flash("_flash_nf")
    render_excluded_nf_manager()

    pending_records = current_process_records_for_tests()

    # Bases recuperadas do banco já são uma análise válida. Isso evita o fluxo
    # ficar preso em "aguardando análise" após trocar de computador/sessão.
    if (
        not st.session_state.get("base_analysis_ready")
        and st.session_state.get("pre_notes_db_loaded")
        and st.session_state.get("mrp_db_loaded")
    ):
        _refresh_missing_mrp_analysis()
        st.session_state.base_analysis_ready = True
        st.session_state.base_analysis_at = now_local().isoformat(timespec="seconds")

    # Registros no Supabase NÃO implicam que os PDFs/ZIPs estejam disponíveis:
    # o banco guarda metadados, não os bytes. Nunca redirecionar à Etapa 3
    # automaticamente por histórico de outra sessão.
    _awaiting_remote = _awaiting_send_records(pending_records)

    try:
        _flow_stage = int(st.session_state.get("nf_flow_stage", 1))
    except Exception:
        _flow_stage = 1
    if _flow_stage not in {1, 2, 3}:
        _flow_stage = 1
        st.session_state.nf_flow_stage = 1

    if _flow_stage == 2:
        _deferred_message = st.session_state.pop("_nf_stage2_deferred_message", "")
        if _deferred_message:
            st.success(_deferred_message)
        _nav1, _nav2 = st.columns([1, 3])
        if _nav1.button(
            "VOLTAR À BASE",
            use_container_width=True,
            key="flow_back_to_pre",
        ):
            _set_nf_flow_stage(1)
            st.rerun()

        render_document_linking_stage()

        _analysis_stage2 = st.session_state.get("analysis")
        _can_continue_stage2 = False
        if (
            isinstance(_analysis_stage2, pd.DataFrame)
            and not _analysis_stage2.empty
        ):
            # render_document_linking_stage() já atualiza analysis com
            # apply_cross_checks + recalc. Repetir aqui a cada interação
            # duplicava trabalho sem mudar o resultado fiscal.
            _nf_batch_audit = _audit_selected_nf_batch(
                selected_pending_pre_notes(),_analysis_stage2
            )
            _can_continue_stage2 = bool(
                _nf_batch_audit["selecionadas"] > 0
                and not _nf_batch_audit["faltantes"]
                and not _nf_batch_audit["extras"]
                and not _selected_nf_selection_gaps()
                and st.session_state.get("nf_documents_analyzed_signature")
                and st.session_state.get("nf_documents_analyzed_signature")
                == st.session_state.get("nf_documents_current_signature")
                and not treatment_mask(_analysis_stage2).any()
                and not st.session_state.get("cte_rejected")
                and not any(
                    item.get("vinculado_base")
                    for item in (st.session_state.get("prefilter_rejected") or [])
                )
            )

        if st.button(
            "VALIDAR E CONTINUAR PARA ARQUIVO PRONTO",
            type="primary",
            use_container_width=True,
            disabled=not _can_continue_stage2,
            key="flow_to_ready_file",
        ):
            _set_nf_flow_stage(3)
            st.rerun()
        st.stop()

    if _flow_stage == 3:
        _nav1, _nav2, _nav3 = st.columns([1, 1, 2])
        if _nav1.button(
            "VOLTAR ÀS PRÉ-NOTAS",
            use_container_width=True,
            key="flow_back_to_base_from_final",
        ):
            _set_nf_flow_stage(1)
            st.rerun()
        if _nav2.button(
            "VOLTAR AOS DOCUMENTOS",
            use_container_width=True,
            key="flow_back_to_documents",
        ):
            _set_nf_flow_stage(2)
            st.rerun()

        render_ready_file_stage()
        st.stop()

    # Recuperação orientada de lotes com metadados salvos, mas sem ZIP
    # recuperável nesta sessão. A pessoa escolhe a ação; não há exclusão automática.
    if not _awaiting_remote.empty:
        st.warning(
            f"EXISTEM {len(_awaiting_remote)} REGISTRO(S) COM GERAÇÃO INDICADA "
            "NO BANCO, MAS AINDA SEM ENVIO CONFIRMADO. "
            "ESTES REGISTROS NÃO GARANTEM QUE O ZIP TENHA SIDO BAIXADO. "
            "A navegação foi liberada; os XMLs e os registros históricos permanecem preservados."
        )
        _pending_batches = _awaiting_remote.copy()
        if "lote_id" not in _pending_batches.columns:
            _pending_batches["lote_id"] = "SEM IDENTIFICAÇÃO"
        _pending_batches["lote_id"] = (
            _pending_batches["lote_id"].fillna("SEM IDENTIFICAÇÃO")
            .astype(str).replace("", "SEM IDENTIFICAÇÃO")
        )
        with st.expander(
            f"RECUPERAÇÃO DE LOTES NÃO ENVIADOS ({len(_awaiting_remote)} REGISTROS)",
            expanded=True,
        ):
            _batch_options = {}
            for _batch_id, _batch_group in _pending_batches.groupby("lote_id",sort=False):
                _batch_options[f"{_batch_id} · {len(_batch_group)} DOCUMENTO(S)"] = (
                    _batch_id,_batch_group
                )
            _batch_label=st.selectbox(
                "LOTE PARA CONFERÊNCIA OU REPROCESSAMENTO",
                list(_batch_options),
                key="nf_recovery_batch_select",
            )
            _batch_id,_batch_group=_batch_options[_batch_label]
            _batch_view = add_cte_links_to_batch_view(_batch_group)
            _view_cols=[
                _c for _c in (
                    "tipo_documento","numero_nf","numero_cte",
                    "nfs_vinculadas","ctes_vinculados","fornecedor_padrao",
                    "arquivo_final","status","pdf_criado_em"
                ) if _c in _batch_view.columns
            ]
            _setta_dataframe(
                _batch_view[_view_cols].copy(),
                hide_index=True,use_container_width=True,height=300,
                column_config={
                    "nfs_vinculadas": st.column_config.TextColumn(
                        "NFs VINCULADAS", width="medium"
                    ),
                    "ctes_vinculados": st.column_config.TextColumn(
                        "CT-es VINCULADOS", width="medium"
                    ),
                },
            )
            st.caption(
                "A confirmação de envio deve ser usada SOMENTE quando os arquivos "
                "tiverem sido realmente gerados, baixados e encaminhados. "
                "Para refazer arquivos perdidos, reabra apenas o lote selecionado."
            )
            _confirm_col,_restart_col=st.columns(2)
            if _confirm_col.button(
                "CONFERIR ENVIO DO LOTE",
                key="nf_recovery_open_send",use_container_width=True,
            ):
                st.session_state["_nf_send_confirmation_batch"]=_batch_id
                _set_nf_flow_stage(3)
                st.rerun()
            _reopen = _restart_col.checkbox(
                "AUTORIZO REABRIR ESTE LOTE",
                key=f"nf_recovery_reopen_confirm_{_batch_id}",
                help=(
                    "Apaga SOMENTE os registros de geração não enviados "
                    "deste lote para permitir refazer o processamento. "
                    "Não apaga XMLs da biblioteca nem registros enviados."
                ),
            )
            st.caption(
                "REABRIR: remove do histórico operacional somente as linhas "
                "REALIZADO/PDF CRIADO ainda sem envio do lote escolhido. "
                "Essa ação exige sua confirmação e será registrada pela operação do banco."
            )
            if st.button(
                "REABRIR LOTE PARA GERAR NOVAMENTE",
                type="secondary",use_container_width=True,
                disabled=not _reopen,key="nf_recovery_restart_batch",
            ):
                _batch_ids = (
                    _batch_group["id"].dropna().astype(str).tolist()
                    if "id" in _batch_group.columns else []
                )
                if not _batch_ids:
                    st.error("Não foi possível identificar os registros a reabrir.")
                elif not (SAVE_NF_HISTORY and db.configured()):
                    st.error("A recuperação exige conexão com o banco de registros.")
                else:
                    try:
                        _result = db.restart_pending_process_records(_batch_ids)
                        _count=int((_result or {}).get("reiniciados") or 0)
                        if _count != len(_batch_ids):
                            st.error(
                                f"Reabertos {_count} de {len(_batch_ids)} registros. "
                                "Confira se outra sessão alterou o lote."
                            )
                        else:
                            _invalidate_process_cache()
                            _reset_nf_session_flow()
                            set_flash(
                                "_flash_nf","success",
                                f"{_count} registro(s) não enviado(s) do lote "
                                f"{_batch_id} reabertos. Selecione novamente as NFs "
                                "e processe os XMLs na Etapa 2."
                            )
                            st.rerun()
                    except Exception as exc:
                        st.error(f"Não foi possível reabrir o lote: {exc}")

    pre_base = st.session_state.pre_notes.copy()
    pending_pre = current_pending_pre_notes()

    pre_keys = set()
    if isinstance(pre_base, pd.DataFrame) and not pre_base.empty:
        if "chave_validacao" not in pre_base.columns:
            pre_base["chave_validacao"] = pre_base.apply(
                lambda row: pre_note_key(row.get("numero_nf"), row.get("cnpj")), axis=1
            )
        pre_keys = set(pre_base["chave_validacao"].dropna().astype(str).tolist())

    pdf_without_pre = pd.DataFrame()
    if not pending_records.empty:
        temp = pending_records.copy()
        temp["chave_validacao"] = temp.apply(
            lambda row: pre_note_key(row.get("numero_nf"), row.get("cnpj_fornecedor")), axis=1
        )
        pdf_without_pre = temp[
            temp["chave_validacao"].ne("") & ~temp["chave_validacao"].isin(pre_keys)
        ].copy()

    selected_pending = pd.DataFrame()
    pend_pre_tab = st.container()

    with pend_pre_tab:
        section_band(
            "01 · PENDÊNCIAS",
            "PRÉ-NOTAS PENDENTES",
        )
        show_last_update("pre")
        if pre_base.empty:
            empty_state(
                "BASE DE PRÉ-NOTAS NÃO CARREGADA · VERIFIQUE A CENTRAL DE DADOS"
            )
        elif pending_pre.empty:
            empty_state("NENHUMA PRÉ-NOTA PENDENTE")
        else:
            # Complementa a carga com o fornecedor padrão usando o CNPJ.
            supplier_base = supplier_dataframe(st.session_state.suppliers)
            supplier_map = {}
            if not supplier_base.empty:
                supplier_map = (
                    supplier_base[
                        supplier_base["cnpj"].fillna("").astype(str).str.strip().ne("")
                    ]
                    .drop_duplicates("cnpj", keep="first")
                    .set_index("cnpj")["nome_padrao"]
                    .to_dict()
                )

            pending_view = pending_pre.copy()
            # Preserva a mesma chave usada pela base persistida, antes do
            # preenchimento meramente visual do fornecedor por CNPJ.
            pending_view["_flow_key"] = pending_pre.apply(flow_nf_key,axis=1)
            pending_view["cnpj"] = pending_view["cnpj"].map(digits_only)
            if "fornecedor" not in pending_view.columns:
                pending_view["fornecedor"] = ""
            pending_view["fornecedor"] = (
                pending_view["fornecedor"]
                .fillna("")
                .astype(str)
                .str.strip()
            )
            supplier_fallback = pending_view["cnpj"].map(supplier_map).fillna("").astype(str).str.strip()
            pending_view["fornecedor"] = pending_view["fornecedor"].where(
                pending_view["fornecedor"].ne(""),
                supplier_fallback,
            ).replace("", "NÃO LOCALIZADO")
            if "recebedor" not in pending_view.columns:
                pending_view["recebedor"] = ""
            # Situação documental da NF dentro da sessão atual.
            cte_by_pre_key = {}
            linked_nf_keys = set()
            analysis_now = st.session_state.get("analysis")
            if isinstance(analysis_now, pd.DataFrame) and not analysis_now.empty:
                analysis_by_file = {
                    str(row.get("file_id") or ""): row.to_dict()
                    for _, row in analysis_now.iterrows()
                    if str(row.get("file_id") or "").strip()
                }
                for nf_row in analysis_by_file.values():
                    key = pre_note_key(
                        nf_row.get("numero_nf"),
                        nf_row.get("cnpj_fornecedor"),
                    )
                    if key:
                        linked_nf_keys.add(key)

                for cte in st.session_state.get("cte_links") or []:
                    cte_number = str(cte.get("numero_cte") or "").strip()
                    if not cte_number:
                        cte_number = "VINCULADO"
                    for file_id in cte.get("linked_file_ids") or []:
                        nf_row = analysis_by_file.get(str(file_id) or "")
                        if not nf_row:
                            continue
                        key = pre_note_key(
                            nf_row.get("numero_nf"),
                            nf_row.get("cnpj_fornecedor"),
                        )
                        if not key:
                            continue
                        cte_by_pre_key.setdefault(key, [])
                        if cte_number not in cte_by_pre_key[key]:
                            cte_by_pre_key[key].append(cte_number)

            def _cte_status(row):
                key = pre_note_key(
                    row.get("numero_nf"),
                    row.get("cnpj"),
                )
                values = cte_by_pre_key.get(key, [])
                if not values:
                    return "SEM CT-e"
                if len(values) == 1:
                    return f"CT-e {values[0]}"
                return f"{len(values)} CT-es"

            pending_view["cte"] = pending_view.apply(
                _cte_status,
                axis=1,
            )

            def _document_status(row):
                key = pre_note_key(
                    row.get("numero_nf"),
                    row.get("cnpj"),
                )
                return (
                    "NF-e VINCULADA"
                    if key in linked_nf_keys
                    else "PENDENTE DE DOCUMENTO"
                )

            pending_view["validacao_documento"] = pending_view.apply(
                _document_status,
                axis=1,
            )
            pending_view["data_nf"] = pending_view.apply(
                lambda row: date_nf_key(row.get("data_pre_nota"), row.get("numero_nf")),
                axis=1,
            )

            impact_summary = st.session_state.get("mrp_priority_summary")
            if isinstance(impact_summary, pd.DataFrame) and not impact_summary.empty:
                match_results = pending_view.apply(
                    lambda row: match_pre_note_to_mrp(row, impact_summary),
                    axis=1,
                )

                api_live = bool(
                    (_cached_materials_api_status() or {}).get("disponivel")
                )
                pending_view["prioridade"] = match_results.map(
                    lambda result: (
                        str(result["row"].get("prioridade") or "ERRO")
                        if result.get("matched") and result.get("row")
                        else (
                            "AGUARDANDO NF/STSUP01"
                            if api_live
                            else "ERRO"
                        )
                    )
                )
                pending_view["data_cm"] = match_results.map(
                    lambda result: (
                        result["row"].get("data_cm")
                        if result.get("matched") and result.get("row")
                        else None
                    )
                )
                pending_view["ops_mrp"] = match_results.map(
                    lambda result: (
                        str(result["row"].get("ops") or "")
                        if result.get("matched") and result.get("row")
                        else ""
                    )
                )
                pending_view["situacao_mrp"] = match_results.map(
                    lambda result: (
                        str(result.get("situacao") or "ERRO")
                        if result.get("matched")
                        else (
                            "MATERIAIS API CONECTADA — NF NÃO LOCALIZADA NO STSUP01 ATUAL"
                            if api_live
                            else str(result.get("situacao") or "ERRO")
                        )
                    )
                )
                pending_view["aderencia_fornecedor"] = match_results.map(
                    lambda result: int(result.get("score_fornecedor") or 0)
                )
            else:
                api_live = bool(
                    (_cached_materials_api_status() or {}).get("disponivel")
                )
                pending_view["prioridade"] = (
                    "AGUARDANDO NF/STSUP01"
                    if api_live
                    else "AGUARDANDO CARGA MRP"
                )
                pending_view["data_cm"] = None
                pending_view["ops_mrp"] = ""
                pending_view["situacao_mrp"] = (
                    "MATERIAIS API CONECTADA — AGUARDANDO BASE NF/STSUP01"
                    if api_live
                    else "IMPACTO MRP NÃO CARREGADO"
                )
                pending_view["aderencia_fornecedor"] = 0

            def _pending_treatment_label(row):
                situacao = str(row.get("situacao_mrp") or "").strip().upper()
                prioridade = str(row.get("prioridade") or "").strip().upper()
                documento = str(
                    row.get("validacao_documento") or ""
                ).strip().upper()

                mrp_ok = situacao.startswith("OK")
                mrp_waiting = situacao.startswith(
                    "MATERIAIS API CONECTADA"
                )
                if mrp_waiting:
                    return "AGUARDANDO NF/STSUP01"
                if not mrp_ok and situacao != "IMPACTO MRP NÃO CARREGADO":
                    return "REVISAR VÍNCULO NF"
                if documento == "NF-E VINCULADA":
                    if prioridade == "ALTA":
                        return "PRIORIDADE / PRONTO"
                    return "PRONTO PARA GERAÇÃO"
                if prioridade == "ALTA":
                    return "PRIORIDADE MRP"
                return "AGUARDANDO DOCUMENTO"

            pending_view["tratativa"] = pending_view.apply(
                _pending_treatment_label,
                axis=1,
            )

            mrp_status = (
                pending_view["situacao_mrp"]
                .fillna("")
                .astype(str)
                .str.upper()
                .str.strip()
            )
            mrp_errors = int(
                (
                    ~mrp_status.str.startswith("OK")
                    & ~mrp_status.str.startswith("MATERIAIS API CONECTADA")
                    & ~mrp_status.eq("IMPACTO MRP NÃO CARREGADO")
                ).sum()
            )
            if mrp_errors:
                st.error(
                    f"{mrp_errors} PRÉ-NOTA(S) EXIGEM REVISÃO DE VÍNCULO COM O STSUP01."
                )


            # Filtros ficam diretamente nos cabeçalhos da grade.
            filtered = pending_view.copy()

            priority_order = {
                "ERRO": 0,
                "ALTA": 1,
                "BAIXA": 2,
                "AGUARDANDO NF/STSUP01": 3,
                "AGUARDANDO CARGA MRP": 4,
            }
            filtered["_priority_order"] = (
                filtered["prioridade"].map(priority_order).fillna(9)
            )
            filtered = filtered.sort_values(
                ["_priority_order", "data_cm", "data_pre_nota", "numero_nf"],
                ascending=[True, True, False, True],
                na_position="last",
            ).drop(columns="_priority_order")

            # Tabela operacional no padrão nativo do aplicativo.
            editor_view = filtered.copy()
            # _flow_key veio da base original e permanece idêntica após salvar.
            # A seleção é um rascunho; só fica efetiva após SALVAR DADOS.
            current_keys = set(editor_view["_flow_key"].astype(str))
            draft = st.session_state.get("nf_stage1_selection_draft")
            saved = st.session_state.get("nf_stage1_selection")
            chosen = (
                current_keys if saved is None and draft is None
                else set(draft if draft is not None else saved or set()) & current_keys
            )
            editor_view.insert(0, "Selecionar", editor_view["_flow_key"].isin(chosen))

            table_cols = [
                "Selecionar",
                "_flow_key",
                "data_pre_nota",
                "numero_nf",
                "fornecedor",
                "recebedor",
                "prioridade",
            ]

            # Evitar st.form: ele só envia as caixas após o submit e congela
            # o contador. O fragmento atualiza somente a grade ao clicar.
            pending_editor = _render_stage1_pending_selection_live(
                editor_view[table_cols],
                table_cols,
                int(st.session_state.get("_nf_stage1_editor_rev") or 0),
            )
            selected_pending = pending_editor[
                pending_editor["Selecionar"].fillna(False).astype(bool)
            ].copy()
            s1, s2, s3, s4 = st.columns([2, 1, 1, 2])
            save_receivers = s1.button(
                "SALVAR SELEÇÃO E CONTINUAR", type="primary",
                use_container_width=True, key="nf_stage1_save_selection",
            )
            mark_all_stage1 = s2.button(
                "MARCAR TODAS", use_container_width=True,
                key="nf_stage1_mark_all",
            )
            unmark_all_stage1 = s3.button(
                "DESMARCAR TODAS", use_container_width=True,
                key="nf_stage1_unmark_all",
            )
            exclude_selected = s4.button(
                "EXCLUIR SELECIONADAS DO FLUXO", use_container_width=True,
                key="nf_stage1_exclude_selected",
            )
            if mark_all_stage1 or unmark_all_stage1:
                st.session_state.nf_stage1_selection_draft = (
                    set(current_keys) if mark_all_stage1 else set()
                )
                st.session_state["_nf_stage1_editor_rev"] += 1
                st.rerun()
            if not (save_receivers or exclude_selected):
                st.caption("DADOS E SELEÇÃO SERÃO GRAVADOS AO CLICAR EM SALVAR SELEÇÃO E CONTINUAR.")

            if save_receivers:
                receiver_map = {
                    str(row.get("_flow_key") or ""): str(
                        row.get("recebedor") or ""
                    ).strip()
                    for _, row in pending_editor.iterrows()
                    if str(row.get("_flow_key") or "").strip()
                }
                date_map = {
                    str(row.get("_flow_key") or ""): normalized_business_date(
                        row.get("data_pre_nota")
                    )
                    for _, row in pending_editor.iterrows()
                    if str(row.get("_flow_key") or "").strip()
                }

                updated_pre = st.session_state.pre_notes.copy()
                updated_pre["recebedor"] = updated_pre.apply(
                    lambda row: receiver_map.get(
                        flow_nf_key(row),
                        str(row.get("recebedor") or "").strip(),
                    ),
                    axis=1,
                )
                updated_pre["data_pre_nota"] = updated_pre.apply(
                    lambda row: (
                        date_map.get(flow_nf_key(row))
                        or normalized_business_date(
                            row.get("data_pre_nota")
                        )
                    ),
                    axis=1,
                )
                st.session_state.pre_notes = updated_pre
                persist_pre_notes_current(
                    "Ajuste manual de dados de recebimento"
                )
                st.session_state.nf_stage1_selection = set(
                    selected_pending["_flow_key"].fillna("").astype(str).tolist()
                )
                st.session_state.nf_selected_flow_keys = set(st.session_state.nf_stage1_selection)
                st.session_state.nf_stage1_selection_draft = None
                st.session_state.nf_stage1_selection_saved = True
                st.session_state["_nf_stage1_editor_rev"] += 1

                analysis = st.session_state.analysis.copy()
                if isinstance(analysis, pd.DataFrame) and not analysis.empty:
                    if "pre_nota_recebedor" not in analysis.columns:
                        analysis["pre_nota_recebedor"] = ""
                    analysis["pre_nota_recebedor"] = analysis.apply(
                        lambda row: receiver_map.get(
                            flow_nf_key(row),
                            str(
                                row.get("pre_nota_recebedor")
                                or row.get("recebedor")
                                or ""
                            ).strip(),
                        ),
                        axis=1,
                    )
                    analysis["pre_nota_data"] = analysis.apply(
                        lambda row: (
                            date_map.get(flow_nf_key(row))
                            or normalized_business_date(
                                row.get("pre_nota_data")
                                or row.get("pre_nota_em")
                            )
                        ),
                        axis=1,
                    )
                    st.session_state.analysis = recalc(
                        apply_cross_checks(analysis)
                    )

                if _activate_nf_document_batch(
                    set(st.session_state.nf_stage1_selection)
                ):
                    st.rerun()
                else:
                    st.error(
                        "NÃO FOI POSSÍVEL FORMAR O LOTE. Revise as NFs "
                        "selecionadas e confirme novamente."
                    )

            if exclude_selected:
                selected_keys = set(
                    selected_pending.get(
                        "_flow_key",
                        pd.Series(dtype=str),
                    )
                    .fillna("")
                    .astype(str)
                    .loc[lambda values: values.ne("")]
                    .tolist()
                )

                if not selected_keys:
                    st.warning(
                        "Selecione pelo menos uma NF para excluir do fluxo."
                    )
                else:
                    selected_nfs = (
                        selected_pending.get(
                            "numero_nf",
                            pd.Series(dtype=str),
                        )
                        .map(normalized_nf)
                        .loc[lambda values: values.ne("")]
                        .tolist()
                    )
                    _register_excluded_nfs(
                        selected_nfs,
                        reason="Exclusão manual do fluxo",
                        source="PRÉ-NOTAS",
                    )

                    excluded = set(
                        st.session_state.get("excluded_flow_keys")
                        or set()
                    )
                    excluded.update(selected_keys)
                    st.session_state.excluded_flow_keys = excluded

                    current_pre = st.session_state.pre_notes.copy()
                    keep_mask = ~current_pre.apply(
                        flow_nf_key,
                        axis=1,
                    ).isin(selected_keys)
                    st.session_state.pre_notes = (
                        current_pre[keep_mask]
                        .copy()
                        .reset_index(drop=True)
                    )
                    persist_pre_notes_current(
                        "Exclusão manual do fluxo"
                    )

                    analysis = st.session_state.analysis.copy()
                    removed_file_ids = set()
                    if (
                        isinstance(analysis, pd.DataFrame)
                        and not analysis.empty
                    ):
                        remove_mask = analysis.apply(
                            flow_nf_key,
                            axis=1,
                        ).isin(selected_keys)
                        if "file_id" in analysis.columns:
                            removed_file_ids = set(
                                analysis.loc[
                                    remove_mask,
                                    "file_id",
                                ]
                                .fillna("")
                                .astype(str)
                                .loc[lambda values: values.ne("")]
                                .tolist()
                            )
                        st.session_state.analysis = (
                            analysis.loc[~remove_mask]
                            .copy()
                            .reset_index(drop=True)
                        )

                    if removed_file_ids:
                        for file_id in removed_file_ids:
                            st.session_state.pdfs.pop(file_id, None)

                        kept_ctes = []
                        for cte_item in (
                            st.session_state.get("cte_links") or []
                        ):
                            linked_ids = [
                                str(value)
                                for value in (
                                    cte_item.get("linked_file_ids")
                                    or []
                                )
                                if str(value).strip()
                            ]
                            remaining_ids = [
                                value
                                for value in linked_ids
                                if value not in removed_file_ids
                            ]
                            if remaining_ids:
                                cte_item = dict(cte_item)
                                cte_item["linked_file_ids"] = (
                                    remaining_ids
                                )
                                kept_ctes.append(cte_item)
                        st.session_state.cte_links = kept_ctes

                    _refresh_missing_mrp_analysis()
                    st.rerun()

            st.caption(
                f"{len(filtered)} DE {len(pending_view)} PRÉ-NOTA(S) EXIBIDA(S)"
            )

        # Antes era apenas uma grade informativa: agora o operador pode
        # selecionar individualmente as NFs do Protheus e adicioná-las ao fluxo.
        # Exceções do MRP ficam recolhidas por padrão.
        _not_linked = (
            _refresh_missing_mrp_analysis()
            if st.session_state.get("base_analysis_ready")
            else pd.DataFrame()
        )
        if isinstance(_not_linked, pd.DataFrame) and not _not_linked.empty:
            with st.expander(
                f"NFs DO PROTHEUS SEM VÍNCULO NAS PRÉ-NOTAS ({len(_not_linked)})",
                expanded=bool(st.session_state.get("_nf_missing_mrp_keep_open", False)),
            ):
                render_mrp_missing_pre_treatments(_not_linked)

        # A confirmação da base ocorre junto ao salvamento da seleção.
        # Um segundo botão gerava rerun extra e permitia avanço com estado antigo.

        st.stop()


elif page == "Impressão Avulsa":
    # A geração convencional mantém seu acesso próprio no menu lateral.
    # Sem abas internas: esta página trata exclusivamente impressões avulsas.
    def _resolve_avulsa_stamp(meta, info):
        row = {
            "numero_nf": str(meta.numero_nf),
            "cnpj_fornecedor": str(meta.cnpj_emitente),
            "fornecedor_lido": str(meta.emitente),
            "fornecedor_padrao": supplier_name_from_cnpj(meta.cnpj_emitente)
            or str(meta.emitente),
        }
        pre_match = match_document_to_pre_note(row)
        pre = pre_match.get("row") if pre_match.get("matched") else None
        fields = operational_fields_from_nf_load(pre, row)
        return {
            "data_chegada": (
                normalized_business_date(pre.get("data_pre_nota"))
                if pre else None
            ),
            "cr": str(fields.get("cr") or "").strip(),
            "desc_cr": str(fields.get("desc_cr") or "").strip(),
            "natureza": str(fields.get("natureza") or "").strip(),
            "recebido_por": str(pre.get("recebedor") or "").strip() if pre else "",
            "pre_nota_status": str(pre.get("status") or "").strip() if pre else "",
        }

    def _register_avulsa_records(rows):
        result = db.register_avulsa_records(rows)
        _invalidate_process_cache()
        return result

    nf_avulsa.render_page(
        resolve_stamp=_resolve_avulsa_stamp,
        supplier_resolver=supplier_name_from_cnpj,
        validate_tomador=cte_tomador_confirmed_setta,
        company_sigla=company_sigla_from_document,
        register_records=_register_avulsa_records,
    )


elif page == "Configurações":
    st.markdown(
        '<div class="section-title">CONFIGURAÇÕES</div>',
        unsafe_allow_html=True,
    )
    render_file_processing()
    render_accounting_email_preview()
    # Consulta administrativa opcional; importar XMLs é exclusivo do Monitor.
    # Não renderiza nem consulta o acervo até a solicitação do usuário.
    if st.toggle("Consultar acervo XML e permissões", key="nf_xml_settings_open"):
        nf_xml_library.render_page()


st.markdown(f'<div class="footer">{cfg["footer"]}</div>', unsafe_allow_html=True)
