"""Autorização da interface do Fechamento e calendário operacional."""
from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime
from time import monotonic
from zoneinfo import ZoneInfo

ADMIN_KEY = "_fm_authenticated_admin"
ADMIN_SECONDS = 2 * 60 * 60


def business_today() -> date:
    return datetime.now(ZoneInfo("America/Sao_Paulo")).date()


def month_bounds(today: date | None = None) -> tuple[date, date]:
    today = today or business_today()
    return today.replace(day=1), today.replace(day=monthrange(today.year, today.month)[1])


def is_admin(session, *, now=None) -> bool:
    grant = session.get(ADMIN_KEY)
    if not isinstance(grant, tuple) or len(grant) != 2:
        return False
    user_id, expires = grant
    if not user_id or not isinstance(expires, (int, float)):
        return False
    return (monotonic() if now is None else now) < expires


def authenticate_admin(session, rpc, login, password, *, now=None) -> bool:
    session.pop(ADMIN_KEY, None)
    if not str(login or "").strip() or not password:
        return False
    data = rpc("operahub_auth_user", {
        "p_login": str(login).strip(),
        "p_password": password,
    }, timeout=15)
    if not isinstance(data, list) or len(data) != 1:
        return False
    user = data[0]
    if not isinstance(user, dict) or user.get("role") != "admin" or not user.get("id"):
        return False
    session[ADMIN_KEY] = (str(user["id"]), (monotonic() if now is None else now) + ADMIN_SECONDS)
    return True


def reset_access_state(session):
    # Não reutilizar controles ou arquivos gerados numa sessão privilegiada.
    exact = {"cb_month", "cb_adjustment_history_month", "fm_dashboard_detail",
             "fm_reports_ready", "fm_reports_error", "fm_reports_audit_notes",
             "fm_mov_month", "fm_mov_period", "fm_mov_area", "fm_mov_history",
             "fm_mov_excel", "fm_pmp_period", "fm_pmp_period_mode",
             "fm_pmp_page", "fm_pmp_open_op", "fm_feeder_month",
             "fm_pmp_exact_op_result", "fm_pmp_exact_op_number", "_fm_refresh_movement_sources"}
    for key in list(session.keys()):
        if key in exact or str(key).startswith(("fm_pmp_download_", "fm_mov_download_", "fm_reports_download")):
            session.pop(key, None)


def public_month_rows(rows, month: date):
    key = month.replace(day=1).isoformat()
    return [row for row in rows if str(row.get("competencia") or "")[:10] == key]


def access_level(session):
    if not is_admin(session) and ADMIN_KEY in session:
        session.pop(ADMIN_KEY, None)
        reset_access_state(session)
    return is_admin(session)


def render_access(st, rpc):
    admin = access_level(st.session_state)
    with st.expander("Sessão ADM" if admin else "Entrar como ADM",
                     icon=":material/lock_open:" if admin else ":material/lock:",
                     expanded=False):
        if admin:
            st.caption("Histórico completo liberado.")
            if st.button("Sair do modo administrador", key="fm_admin_logout", width="stretch"):
                st.session_state.pop(ADMIN_KEY, None)
                reset_access_state(st.session_state)
                st.rerun()
        else:
            st.caption("Consulta e exportação do histórico.")
            with st.form("fm_admin_login", clear_on_submit=True, border=False):
                login = st.text_input("Usuário ou e-mail")
                password = st.text_input("Senha", type="password")
                submitted = st.form_submit_button("Entrar", type="primary", width="stretch")
            if submitted:
                try:
                    accepted = authenticate_admin(st.session_state, rpc, login, password)
                except Exception:
                    st.error("Não foi possível validar o login. Tente novamente.")
                else:
                    if accepted:
                        reset_access_state(st.session_state)
                        st.rerun()
                    else:
                        st.error("Credenciais inválidas ou conta sem permissão de administrador.")
    return is_admin(st.session_state)
