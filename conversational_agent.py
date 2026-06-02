import sys
from typing import Optional

from claude_gaql import build_query_plan
from google_ads_runner import (
    load_google_ads_client,
    execute_gaql_query,
)
from formatter import format_results_as_table


def _get_customer_id() -> str:
    import os

    cid = os.getenv("GOOGLE_ADS_CUSTOMER_ID", "").replace("-", "").strip()
    if not cid:
        raise RuntimeError(
            "No se ha encontrado GOOGLE_ADS_CUSTOMER_ID.\n"
            "Configúralo en el archivo '.env' o como variable de entorno."
        )
    return cid


def run_single_question(question: str, customer_id: Optional[str] = None) -> None:
    try:
        client = load_google_ads_client("google-ads.yaml")
    except RuntimeError as exc:
        print(f"Error: {exc}")
        return

    try:
        if customer_id is None:
            customer_id = _get_customer_id()
    except RuntimeError as exc:
        print(f"Error: {exc}")
        return

    print(f"\nPregunta: {question}\n")

    try:
        plan = build_query_plan(question)
    except Exception as exc:
        print(f"Error al generar la consulta:\n{exc}")
        return

    print(f"GAQL: {plan.gaql}")
    if plan.computed_columns:
        print(f"Columnas calculadas: {[c['name'] for c in plan.computed_columns]}")
    print()

    try:
        results = execute_gaql_query(client, customer_id, plan.gaql)
    except RuntimeError as exc:
        print(f"Error: {exc}")
        return

    formatted = format_results_as_table(results)
    print(f"Resultados:\n{formatted}")


def interactive_loop() -> None:
    print("Agente conversacional Google Ads (Claude + GAQL)")
    print("Escribe tu pregunta. 'salir' para terminar.\n")

    while True:
        try:
            question = input("Tú: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nSaliendo.")
            break

        if not question:
            continue
        if question.lower() in {"salir", "exit", "quit"}:
            print("Hasta luego.")
            break

        run_single_question(question)
        print("\n" + "=" * 80 + "\n")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        question = " ".join(sys.argv[1:])
        run_single_question(question)
    else:
        interactive_loop()
