import os
import logging
import threading
import time
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from typing import Optional

import yaml
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

from claude_gaql import build_query_plan
from google_ads_runner import (
    load_mccs,
    list_all_accounts,
    execute_gaql_parallel,
)
from formatter import format_query_results


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent

# Semáforo: máximo 1 query a la vez (Render free = 512MB)
_query_semaphore = threading.Semaphore(1)


# ---------------------------------------------------------------------------
# Config: genera google-ads.yaml y mccs.yaml desde env vars si no existen
# (necesario para Render / Docker donde no hay archivos locales)
# ---------------------------------------------------------------------------

def _ensure_config_files() -> None:
    gads_path = PROJECT_ROOT / "google-ads.yaml"
    if not gads_path.exists():
        dev_token = os.getenv("GOOGLE_ADS_DEVELOPER_TOKEN")
        if not dev_token:
            raise RuntimeError(
                "Falta google-ads.yaml y GOOGLE_ADS_DEVELOPER_TOKEN no está configurado."
            )
        config = {
            "developer_token": dev_token,
            "client_id": os.getenv("GOOGLE_ADS_CLIENT_ID", ""),
            "client_secret": os.getenv("GOOGLE_ADS_CLIENT_SECRET", ""),
            "refresh_token": os.getenv("GOOGLE_ADS_REFRESH_TOKEN", ""),
            "login_customer_id": os.getenv("GOOGLE_ADS_LOGIN_CUSTOMER_ID", ""),
            "use_proto_plus": True,
        }
        with gads_path.open("w") as f:
            yaml.dump(config, f)
        logger.info("google-ads.yaml generado desde variables de entorno")

    mccs_path = PROJECT_ROOT / "mccs.yaml"
    if not mccs_path.exists():
        mccs_raw = os.getenv("MCCS_YAML")
        if not mccs_raw:
            raise RuntimeError(
                "Falta mccs.yaml y MCCS_YAML no está configurado."
            )
        mccs_path.write_text(mccs_raw)
        logger.info("mccs.yaml generado desde variable de entorno")


# ---------------------------------------------------------------------------
# Health check HTTP — Render necesita un puerto abierto para el free tier
# ---------------------------------------------------------------------------

class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, *args):
        pass


def _start_health_server() -> None:
    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info("Health check escuchando en puerto %d", port)


# ---------------------------------------------------------------------------
# Env helpers
# ---------------------------------------------------------------------------

def _get_env(key: str) -> Optional[str]:
    val = os.getenv(key)
    if val:
        return val
    env_path = PROJECT_ROOT / ".slack.env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key:
                return v.strip()
    env_path2 = PROJECT_ROOT / ".env"
    if env_path2.exists():
        for line in env_path2.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key:
                return v.strip()
    return None


# ---------------------------------------------------------------------------
# Filtro de verticales
# ---------------------------------------------------------------------------

def _filter_by_vertical(accounts: list, vertical: str) -> list:
    """Filtra cuentas por vertical de negocio según el nombre de la cuenta."""

    def _is_video(name: str) -> bool:
        n = name.lower()
        return "film" in n or "video" in n

    def _is_app(name: str) -> bool:
        n = name.lower()
        return "app" in n or "multicontent" in n

    def _is_ecommerce(name: str) -> bool:
        return "ecommerce" in name.lower()

    def _is_direct(name: str) -> bool:
        n = name.lower()
        # Direct: explicit match, o no encaja en ninguna otra vertical
        if "direct" in n:
            return True
        return not (_is_video(name) or _is_app(name) or _is_ecommerce(name))

    filters = {
        "video": _is_video,
        "app": _is_app,
        "ecommerce": _is_ecommerce,
        "direct": _is_direct,
    }

    fn = filters.get(vertical)
    if not fn:
        return accounts

    return [a for a in accounts if fn(a.get("name", ""))]


# ---------------------------------------------------------------------------
# Procesamiento de preguntas
# ---------------------------------------------------------------------------

def _process_question(question: str, say, client, channel: str, accounts: list) -> None:
    if not question:
        say("No he entendido la pregunta. Escribe algo.")
        return

    # --- Cola: si hay otra query en curso, avisar y esperar ---
    if not _query_semaphore.acquire(blocking=False):
        say(f":hourglass: Hay otra consulta en curso. Tu pregunta _{question}_ está en cola...")
        _query_semaphore.acquire()  # Esperar turno

    try:
        _do_process_question(question, say, client, channel, accounts)
    finally:
        _query_semaphore.release()


def _do_process_question(question: str, say, client, channel: str, accounts: list) -> None:
    # --- Paso 1: Mensaje inicial (se irá actualizando) ---
    status_msg = say(f":magnifying_glass_tilted_right: *Analizando:* _{question}_")
    ts = status_msg["ts"]

    def _update(text: str, is_final: bool = False) -> None:
        try:
            client.chat_update(channel=channel, ts=ts, text=text)
        except Exception as exc:
            logger.warning("chat_update falló (%d chars): %s", len(text), exc)
            if is_final:
                # Fallback: enviar como mensaje nuevo si la actualización falla
                try:
                    say(text)
                except Exception as exc2:
                    logger.error("Fallback say también falló: %s", exc2)

    # --- Paso 2: Generar plan con Claude ---
    t_start = time.time()
    try:
        plan = build_query_plan(question)
        t_plan = time.time() - t_start
        logger.info("GAQL: %s | filter_mcc=%s | filter_account=%s | vertical=%s",
                     plan.gaql, plan.filter_mcc, plan.filter_account_name, plan.vertical)

        # --- Filtrar cuentas por MCC si se especificó ---
        query_accounts = accounts
        if plan.filter_mcc:
            filter_lower = plan.filter_mcc.lower()
            query_accounts = [
                a for a in accounts
                if filter_lower in a.get("mcc_name", "").lower()
            ]
            if not query_accounts:
                _update(
                    f":magnifying_glass_tilted_right: *Analizando:* _{question}_\n"
                    f":x: No he encontrado cuentas en el MCC *{plan.filter_mcc}*.\n"
                    f"MCCs disponibles: {', '.join(sorted(set(a.get('mcc_name','') for a in accounts)))}"
                )
                return

        # --- Filtrar cuentas por vertical si se especificó ---
        if plan.vertical:
            query_accounts = _filter_by_vertical(query_accounts, plan.vertical)
            if not query_accounts:
                _update(
                    f":magnifying_glass_tilted_right: *Analizando:* _{question}_\n"
                    f":x: No he encontrado cuentas de vertical *{plan.vertical}*"
                    + (f" en el MCC *{plan.filter_mcc}*." if plan.filter_mcc else ".")
                )
                return

        # --- Filtrar cuentas por nombre si se especificó ---
        if plan.filter_account_name:
            name_filter = plan.filter_account_name.lower()
            query_accounts = [
                a for a in query_accounts
                if name_filter in a.get("name", "").lower()
            ]
            if not query_accounts:
                _update(
                    f":magnifying_glass_tilted_right: *Analizando:* _{question}_\n"
                    f":x: No he encontrado cuentas con *'{plan.filter_account_name}'* en el nombre"
                    + (f" en el MCC *{plan.filter_mcc}*." if plan.filter_mcc else ".")
                )
                return

        plan_details = []
        if plan.filter_mcc:
            plan_details.append(f"MCC: {plan.filter_mcc}")
        if plan.vertical:
            vertical_labels = {
                "video": "Video/Entertainment",
                "app": "App/Multicontent",
                "ecommerce": "Ecommerce",
                "direct": "Direct",
            }
            plan_details.append(f"vertical: {vertical_labels.get(plan.vertical, plan.vertical)}")
        if plan.filter_account_name:
            plan_details.append(f"filtro nombre: '{plan.filter_account_name}'")
        if plan.group_by_mcc:
            plan_details.append("agrupado por MCC")
        if plan.sort_field:
            order = ":arrow_up:" if plan.sort_order == "asc" else ":arrow_down:"
            plan_details.append(f"ordenado {order}")
        if plan.computed_columns:
            plan_details.append(f"{len(plan.computed_columns)} columna(s) calculada(s)")
        details_str = " · ".join(plan_details) if plan_details else "consulta directa"

        _update(
            f":magnifying_glass_tilted_right: *Analizando:* _{question}_\n"
            f":white_check_mark: Query generada en {t_plan:.1f}s — {details_str}\n"
            f":hourglass_flowing_sand: Consultando {len(query_accounts)} cuentas en Google Ads..."
        )
    except Exception as exc:
        logger.exception("Error generando plan")
        _update(
            f":magnifying_glass_tilted_right: *Analizando:* _{question}_\n"
            f":x: No he podido interpretar la pregunta:\n```{exc}```"
        )
        return

    # --- Paso 3: Ejecutar query en paralelo ---
    try:
        t0 = time.time()
        all_results = execute_gaql_parallel(
            query_accounts, plan.gaql, config_path="google-ads.yaml"
        )
        t_query = time.time() - t0

        with_data = sum(1 for _, _, _, rows, _ in all_results if rows)
        errors = sum(1 for _, _, _, _, err in all_results if err)
        logger.info(
            "Query en %.1fs — %d con datos, %d errores", t_query, with_data, errors
        )

        _update(
            f":magnifying_glass_tilted_right: *Analizando:* _{question}_\n"
            f":white_check_mark: Query generada en {t_plan:.1f}s — {details_str}\n"
            f":white_check_mark: {len(query_accounts)} cuentas consultadas en {t_query:.0f}s "
            f"({with_data} con datos)\n"
            f":bar_chart: Formateando resultados..."
        )
    except Exception as exc:
        logger.exception("Error ejecutando query")
        _update(
            f":magnifying_glass_tilted_right: *Analizando:* _{question}_\n"
            f":white_check_mark: Query generada en {t_plan:.1f}s — {details_str}\n"
            f":x: Error consultando Google Ads:\n```{exc}```"
        )
        return

    # --- Paso 4: Formatear y enviar resultado final ---
    try:
        logger.info("Formateando %d resultados...", sum(len(r[3]) for r in all_results))
        formatted = format_query_results(all_results, plan)
        logger.info("Formateado OK (%d chars)", len(formatted))
        t_total = time.time() - t_start

        max_len = 2800
        if len(formatted) > max_len:
            formatted = formatted[:max_len] + "\n```\n\n_(Resultado truncado)_"

        # Mensaje final con el resultado
        final_text = (
            f":magnifying_glass_tilted_right: *{question}*\n\n"
            f"{formatted}\n\n"
            f":stopwatch: {t_total:.0f}s total "
            f"(plan {t_plan:.1f}s + query {t_query:.0f}s) · "
            f"{with_data}/{len(query_accounts)} cuentas con datos\n"
            f":gear: `{plan.gaql[:100]}`"
        )
        logger.info("Enviando resultado final (%d chars)", len(final_text))
        _update(final_text, is_final=True)
    except Exception as exc:
        logger.exception("Error formateando")
        _update(
            f":magnifying_glass_tilted_right: *{question}*\n\n"
            f":x: Error al formatear:\n```{exc}```",
            is_final=True,
        )


# ---------------------------------------------------------------------------
# App Slack
# ---------------------------------------------------------------------------

def create_slack_app() -> App:
    bot_token = _get_env("SLACK_BOT_TOKEN")
    signing_secret = _get_env("SLACK_SIGNING_SECRET")

    if not bot_token or not signing_secret:
        raise RuntimeError(
            "Faltan SLACK_BOT_TOKEN y/o SLACK_SIGNING_SECRET.\n"
            "Configúralos como variables de entorno o en .slack.env"
        )

    app = App(token=bot_token, signing_secret=signing_secret)

    mccs = load_mccs("mccs.yaml")
    accounts = list_all_accounts(mccs, config_path="google-ads.yaml")

    logger.info("MCCs configurados: %d", len(mccs))
    logger.info("Cuentas activas: %d", len(accounts))

    @app.event("app_mention")
    def handle_mention(body, say, client):
        event = body.get("event", {})
        text = event.get("text", "") or ""
        channel = event.get("channel", "")
        parts = text.split(">", 1)
        question = parts[1].strip() if len(parts) > 1 else text.strip()
        _process_question(question, say, client, channel, accounts)

    @app.event("message")
    def handle_message(body, say, client):
        event = body.get("event", {})
        logger.info(
            "Evento message recibido: channel_type=%s, bot_id=%s, subtype=%s, text=%s",
            event.get("channel_type"),
            event.get("bot_id"),
            event.get("subtype"),
            (event.get("text") or "")[:50],
        )
        if event.get("bot_id") or event.get("subtype"):
            return
        if event.get("channel_type") != "im":
            return
        channel = event.get("channel", "")
        question = (event.get("text") or "").strip()
        logger.info("DM recibido de usuario: %s", question[:80])
        _process_question(question, say, client, channel, accounts)

    return app


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    _ensure_config_files()
    _start_health_server()

    slack_app_token = _get_env("SLACK_APP_TOKEN")
    if not slack_app_token:
        raise RuntimeError("Falta SLACK_APP_TOKEN")

    app = create_slack_app()
    logger.info("Bot de Slack iniciado. Esperando mensajes...")
    SocketModeHandler(app, slack_app_token).start()
