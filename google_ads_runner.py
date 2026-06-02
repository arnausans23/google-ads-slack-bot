import gc
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Dict, Any, Tuple, Callable, Optional

import yaml
from google.ads.googleads.client import GoogleAdsClient
from google.ads.googleads.errors import GoogleAdsException
from google.protobuf.json_format import MessageToDict


PROJECT_ROOT = Path(__file__).resolve().parent

def _load_google_ads_config(config_path: str = "google-ads.yaml") -> Dict[str, Any]:
    path = PROJECT_ROOT / config_path
    if not path.exists():
        raise RuntimeError(f"No se encontró '{config_path}'.")
    try:
        with path.open("r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception as exc:
        raise RuntimeError(f"Error al leer la configuración de Google Ads: {exc}") from exc


def load_google_ads_client(
    config_path: str = "google-ads.yaml",
    login_customer_id: str = "",
) -> GoogleAdsClient:
    try:
        if not login_customer_id:
            return GoogleAdsClient.load_from_storage(path=config_path)
        config = _load_google_ads_config(config_path)
        config["login_customer_id"] = str(login_customer_id).replace("-", "")
        return GoogleAdsClient.load_from_dict(config)
    except FileNotFoundError:
        raise RuntimeError(f"No se encontró '{config_path}'.")
    except Exception as exc:
        raise RuntimeError(f"Error al cargar el cliente de Google Ads: {exc}") from exc


def _normalize_customer_id(customer_id: str) -> str:
    return str(customer_id).replace("-", "").strip()


def _is_inaccessible_customer_error(message: str) -> bool:
    text = (message or "").lower()
    return (
        "can't be accessed because it is not yet enabled or has been deactivated" in text
        or "not yet enabled or has been deactivated" in text
    )


def load_google_ads_client_for_mcc(mcc: Dict[str, str], config_path: str = "google-ads.yaml") -> GoogleAdsClient:
    mcc_id = _normalize_customer_id(mcc.get("id", ""))
    login_customer_id = _normalize_customer_id(mcc.get("login_customer_id") or mcc_id)
    if not mcc_id:
        raise RuntimeError("MCC sin 'id' válido en mccs.yaml")
    return load_google_ads_client(config_path=config_path, login_customer_id=login_customer_id)


def load_mccs(config_path: str = "mccs.yaml") -> List[Dict[str, str]]:
    path = PROJECT_ROOT / config_path
    if not path.exists():
        raise RuntimeError(f"No se encontró '{config_path}'.")
    with path.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    mccs = cfg.get("mccs", [])
    if not mccs:
        raise RuntimeError(f"No hay MCCs definidos en '{config_path}'.")

    normalized = []
    for raw in mccs:
        mcc_id = _normalize_customer_id(raw.get("id", ""))
        mcc_name = (raw.get("name") or "").strip()
        login_customer_id = _normalize_customer_id(raw.get("login_customer_id") or mcc_id)
        if not mcc_id or not mcc_name:
            raise RuntimeError("Cada MCC debe tener 'id' y 'name' en mccs.yaml")
        normalized.append({
            "id": mcc_id,
            "name": mcc_name,
            "login_customer_id": login_customer_id,
        })
    return normalized


def list_client_accounts(client: GoogleAdsClient, mcc_id: str) -> List[Dict[str, Any]]:
    service = client.get_service("GoogleAdsService")
    query = (
        "SELECT customer_client.id, customer_client.descriptive_name, "
        "customer_client.status, "
        "customer_client.manager "
        "FROM customer_client "
        "WHERE customer_client.manager = FALSE "
        "AND customer_client.status = 'ENABLED'"
    )
    accounts = []
    try:
        stream = service.search_stream(customer_id=mcc_id, query=query)
        for batch in stream:
            for row in batch.results:
                accounts.append({
                    "id": str(row.customer_client.id),
                    "name": row.customer_client.descriptive_name,
                })
    except GoogleAdsException as ex:
        error_lines = [f"Error listando cuentas del MCC {mcc_id}:"]
        for error in ex.failure.errors:
            error_lines.append(f"- {error.message}")
        raise RuntimeError("\n".join(error_lines)) from ex
    return accounts


def list_all_accounts(mccs: List[Dict[str, str]], config_path: str = "google-ads.yaml") -> List[Dict[str, Any]]:
    all_accounts = {}
    for mcc in mccs:
        mcc_id = mcc["id"]
        mcc_name = mcc["name"]
        login_customer_id = mcc.get("login_customer_id", mcc_id)
        try:
            client = load_google_ads_client_for_mcc(mcc, config_path=config_path)
            accounts = list_client_accounts(client, mcc_id)
            for acc in accounts:
                if acc["id"] not in all_accounts:
                    acc["mcc_name"] = mcc_name
                    acc["mcc_id"] = mcc_id
                    acc["login_customer_id"] = login_customer_id
                    all_accounts[acc["id"]] = acc
        except Exception as exc:
            print(f"⚠️ Error listando cuentas del MCC {mcc_name} ({mcc_id}): {exc}")
    return list(all_accounts.values())


def execute_gaql_query(
    client: GoogleAdsClient,
    customer_id: str,
    query: str,
    max_rows: int = 500,
) -> List[Dict[str, Any]]:
    if not query or not query.strip():
        raise ValueError("La consulta GAQL no puede estar vacía.")

    ga_service = client.get_service("GoogleAdsService")
    results: List[Dict[str, Any]] = []

    try:
        stream = ga_service.search_stream(customer_id=customer_id, query=query)
        for batch in stream:
            for row in batch.results:
                row_dict = MessageToDict(row._pb, preserving_proto_field_name=True)
                results.append(row_dict)
                if len(results) >= max_rows:
                    return results
    except GoogleAdsException as ex:
        error_lines = ["Error en la petición Google Ads:"]
        for error in ex.failure.errors:
            error_lines.append(f"- {error.message}")
        raise RuntimeError("\n".join(error_lines)) from ex

    return results


def execute_gaql_all_accounts(
    accounts: List[Dict[str, Any]],
    query: str,
    config_path: str = "google-ads.yaml",
    progress_callback: Optional[Callable[[int, int, str, str], None]] = None,
) -> List[Tuple[str, str, str, List[Dict[str, Any]], str]]:
    all_results = []
    clients_by_login: Dict[str, GoogleAdsClient] = {}
    for account in accounts:
        acc_id = account["id"]
        acc_name = account["name"]
        mcc_name = account.get("mcc_name", "")
        login_customer_id = _normalize_customer_id(account.get("login_customer_id") or account.get("mcc_id") or "")
        try:
            if login_customer_id not in clients_by_login:
                clients_by_login[login_customer_id] = load_google_ads_client(
                    config_path=config_path,
                    login_customer_id=login_customer_id,
                )
            client = clients_by_login[login_customer_id]
            results = execute_gaql_query(client, acc_id, query)
            all_results.append((acc_id, acc_name, mcc_name, results, ""))
            if progress_callback:
                progress_callback(len(all_results), len(accounts), acc_name, "ok")
        except Exception as exc:
            msg = str(exc)
            if _is_inaccessible_customer_error(msg):
                all_results.append((acc_id, acc_name, mcc_name, [], ""))
                if progress_callback:
                    progress_callback(len(all_results), len(accounts), acc_name, "skipped")
                continue
            all_results.append((acc_id, acc_name, mcc_name, [], msg))
            if progress_callback:
                progress_callback(len(all_results), len(accounts), acc_name, "error")
    return all_results


def execute_gaql_parallel(
    accounts: List[Dict[str, Any]],
    query: str,
    config_path: str = "google-ads.yaml",
    max_workers: int = 5,
    timeout_seconds: int = 90,
) -> List[Tuple[str, str, str, List[Dict[str, Any]], str]]:
    """Ejecuta la query GAQL en paralelo contra todas las cuentas (con timeout)."""
    if not accounts:
        return []

    clients_by_login: Dict[str, GoogleAdsClient] = {}
    for account in accounts:
        login_id = _normalize_customer_id(
            account.get("login_customer_id") or account.get("mcc_id") or ""
        )
        if login_id and login_id not in clients_by_login:
            clients_by_login[login_id] = load_google_ads_client(
                config_path=config_path, login_customer_id=login_id
            )

    def _query_one(account: Dict[str, Any]) -> Tuple[str, str, str, List[Dict[str, Any]], str]:
        acc_id = account["id"]
        acc_name = account["name"]
        mcc_name = account.get("mcc_name", "")
        login_id = _normalize_customer_id(
            account.get("login_customer_id") or account.get("mcc_id") or ""
        )
        client = clients_by_login[login_id]
        try:
            results = execute_gaql_query(client, acc_id, query)
            return (acc_id, acc_name, mcc_name, results, "")
        except Exception as exc:
            msg = str(exc)
            if _is_inaccessible_customer_error(msg):
                return (acc_id, acc_name, mcc_name, [], "")
            return (acc_id, acc_name, mcc_name, [], msg)

    all_results: List[Tuple[str, str, str, List[Dict[str, Any]], str]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_query_one, acc): acc for acc in accounts}
        try:
            for future in as_completed(futures, timeout=timeout_seconds):
                try:
                    all_results.append(future.result(timeout=5))
                except Exception as exc:
                    acc = futures[future]
                    all_results.append(
                        (acc["id"], acc["name"], acc.get("mcc_name", ""), [], f"timeout: {exc}")
                    )
        except TimeoutError:
            # Si se agota el timeout global, recoger lo que haya y cancelar el resto
            for f in futures:
                f.cancel()

    gc.collect()
    return all_results
