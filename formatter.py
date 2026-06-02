from typing import List, Dict, Any, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from claude_gaql import QueryPlan


def _flatten_dict(d: Dict[str, Any], parent_key: str = "", sep: str = ".") -> Dict[str, Any]:
    items = []
    for k, v in d.items():
        new_key = f"{parent_key}{sep}{k}" if parent_key else k
        if isinstance(v, dict):
            items.extend(_flatten_dict(v, new_key, sep=sep).items())
        else:
            items.append((new_key, v))
    return dict(items)


def _to_numeric(value: Any) -> float:
    try:
        return float(value)
    except (ValueError, TypeError):
        return 0.0


def _micros_to_currency(value: Any) -> float:
    try:
        return int(value) / 1_000_000
    except (ValueError, TypeError):
        return 0.0


def _fmt_currency(value: float) -> str:
    return f"{value:,.2f}€".replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_number(value: Any) -> str:
    try:
        num = float(value)
        if num == int(num) and "." not in str(value):
            return f"{int(num):,}".replace(",", ".")
        return f"{num:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (ValueError, TypeError):
        return str(value)


def _fmt_percentage(value: float) -> str:
    return f"{value:,.1f}%".replace(",", "X").replace(".", ",").replace("X", ".")


MICROS_FIELDS = {
    "metrics.cost_micros",
    "metrics.average_cpc",
    "metrics.cost_per_conversion_micros",
    "metrics.average_cpm_micros",
}

CURRENCY_FIELDS = {
    "metrics.cost_per_conversion",
}

FRIENDLY_NAMES = {
    "mcc_name": "MCC",
    "account_name": "Cuenta",
    "campaign.name": "Campaña",
    "campaign.status": "Estado",
    "ad_group.name": "Grupo de anuncios",
    "group_placement_view.placement": "Placement",
    "group_placement_view.placement_type": "Tipo",
    "ad_group_criterion.keyword.text": "Keyword",
    "ad_group_criterion.keyword.match_type": "Match type",
    "metrics.cost_micros": "Inversión",
    "metrics.clicks": "Clicks",
    "metrics.impressions": "Impresiones",
    "metrics.conversions": "Conversiones",
    "metrics.ctr": "CTR",
    "metrics.cost_per_conversion": "Coste/Conv.",
    "metrics.average_cpc": "CPC medio",
    "segments.date": "Fecha",
}


def _fmt_cell(key: str, value: Any) -> str:
    if key in MICROS_FIELDS:
        return _fmt_currency(_micros_to_currency(value))
    if key in CURRENCY_FIELDS:
        try:
            return _fmt_currency(float(value))
        except (ValueError, TypeError):
            return str(value)
    if isinstance(value, float) and ("%" in key or key.endswith("ratio")):
        return _fmt_percentage(value)
    if isinstance(value, (int, float)):
        return _fmt_number(value)
    return str(value)


def _build_table(headers: List[str], rows: List[List[str]]) -> str:
    if not rows:
        return "Sin resultados."
    display_headers = [FRIENDLY_NAMES.get(h, h) for h in headers]
    col_widths = [
        max(len(display_headers[i]), *(len(r[i]) for r in rows))
        for i in range(len(headers))
    ]
    header_line = " | ".join(h.ljust(w) for h, w in zip(display_headers, col_widths))
    sep_line = "-+-".join("-" * w for w in col_widths)
    data_lines = [
        " | ".join(cell.ljust(w) for cell, w in zip(row, col_widths))
        for row in rows
    ]
    return "\n".join([header_line, sep_line] + data_lines)


def _apply_computed_columns(
    flat_rows: List[Dict[str, Any]],
    computed_columns: List[Dict[str, Any]],
) -> List[str]:
    """Aplica columnas calculadas y devuelve las claves nuevas."""
    new_keys: List[str] = []
    for col in computed_columns:
        col_name = col["name"]
        op = col["operation"]
        fld = col["field"]
        new_keys.append(col_name)

        if op == "percentage_of_total":
            group_by = col.get("group_by", "")
            group_totals: Dict[str, float] = {}
            for row in flat_rows:
                gk = str(row.get(group_by, "_all")) if group_by else "_all"
                val = _to_numeric(row.get(fld, 0))
                if fld in MICROS_FIELDS:
                    val = _micros_to_currency(row.get(fld, 0))
                group_totals[gk] = group_totals.get(gk, 0.0) + val
            for row in flat_rows:
                gk = str(row.get(group_by, "_all")) if group_by else "_all"
                val = _to_numeric(row.get(fld, 0))
                if fld in MICROS_FIELDS:
                    val = _micros_to_currency(row.get(fld, 0))
                total = group_totals.get(gk, 0.0)
                row[col_name] = (val / total * 100) if total > 0 else 0.0

        elif op == "division":
            fld_b = col.get("field_b", "")
            for row in flat_rows:
                a = _to_numeric(row.get(fld, 0))
                b = _to_numeric(row.get(fld_b, 0))
                if fld in MICROS_FIELDS:
                    a = _micros_to_currency(row.get(fld, 0))
                if fld_b in MICROS_FIELDS:
                    b = _micros_to_currency(row.get(fld_b, 0))
                row[col_name] = (a / b) if b > 0 else 0.0

        elif op == "count_division":
            group_by = col.get("group_by", "")
            # Calcular suma y conteo por grupo
            group_sums: Dict[str, float] = {}
            group_counts: Dict[str, int] = {}
            for row in flat_rows:
                gk = str(row.get(group_by, "_all")) if group_by else "_all"
                val = _to_numeric(row.get(fld, 0))
                if fld in MICROS_FIELDS:
                    val = _micros_to_currency(row.get(fld, 0))
                group_sums[gk] = group_sums.get(gk, 0.0) + val
                group_counts[gk] = group_counts.get(gk, 0) + 1
            for row in flat_rows:
                gk = str(row.get(group_by, "_all")) if group_by else "_all"
                total = group_sums.get(gk, 0.0)
                count = group_counts.get(gk, 1)
                row[col_name] = total / count if count > 0 else 0.0

    return new_keys


def format_query_results(
    all_results: List[Tuple[str, str, str, List[Dict[str, Any]], str]],
    plan: "QueryPlan",
) -> str:
    """Formatea resultados usando el QueryPlan de Claude."""
    if not all_results:
        return "No hay cuentas configuradas."

    flat_rows: List[Dict[str, Any]] = []
    errors: List[str] = []

    for acc_id, acc_name, mcc_name, results, error_msg in all_results:
        if error_msg:
            errors.append(f"⚠️ {acc_name} ({mcc_name})")
            continue
        if not results:
            continue
        for row in results:
            flat = _flatten_dict(row)
            flat["account_name"] = acc_name
            flat["mcc_name"] = mcc_name
            flat_rows.append(flat)

    if not flat_rows:
        out = "No se han encontrado resultados con datos en el periodo indicado."
        if errors:
            out += "\n\n" + "\n".join(errors[:5])
        return out

    # --- Agregar por MCC si se ha pedido ---
    if plan.group_by_mcc:
        flat_rows = _aggregate_by_mcc(flat_rows)

    # --- Columnas calculadas ---
    extra_keys: List[str] = []
    if plan.computed_columns:
        extra_keys = _apply_computed_columns(flat_rows, plan.computed_columns)

        # Si hay count_division, colapsar filas al nivel del group_by
        # (mostrar 1 fila por grupo con el resumen, no miles de filas individuales)
        has_count_div = any(
            c.get("operation") == "count_division" for c in plan.computed_columns
        )
        if has_count_div:
            flat_rows = _collapse_to_group_summary(flat_rows, plan.computed_columns)

    # --- Ordenar ---
    sort_field = plan.sort_field
    if sort_field:
        reverse = plan.sort_order != "asc"
        flat_rows.sort(
            key=lambda r: _sort_value(r, sort_field), reverse=reverse
        )

    # --- Limitar filas para Slack (max 50) ---
    total_rows = len(flat_rows)
    if plan.result_limit and plan.result_limit > 0:
        flat_rows = flat_rows[: plan.result_limit]
    elif total_rows > 50:
        flat_rows = flat_rows[:50]

    # --- Construir tabla ---
    headers = _pick_headers(flat_rows, plan.group_by_mcc, extra_keys)
    table_rows = [
        [_fmt_cell(h, row.get(h, "")) for h in headers]
        for row in flat_rows
    ]
    table = _build_table(headers, table_rows)
    if total_rows > len(flat_rows):
        table += f"\n\n_(Mostrando {len(flat_rows)} de {total_rows} filas)_"

    # --- Total si es MCC-level ---
    total_line = ""
    if plan.group_by_mcc and "metrics.cost_micros" in headers:
        total = sum(_to_numeric(r.get("metrics.cost_micros", 0)) for r in flat_rows)
        total_line = f"\n💰 *Total: {_fmt_currency(_micros_to_currency(total))}*"

    result = f"```\n{table}\n```{total_line}"
    if errors:
        result += f"\n\n_{len(errors)} cuenta(s) con error omitidas_"
    return result


def _collapse_to_group_summary(
    flat_rows: List[Dict[str, Any]],
    computed_columns: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Cuando hay count_division, colapsa las filas individuales en una fila por grupo.
    Ej: 200 filas de placements de CuentaA → 1 fila con inversión total, nº placements, ratio.
    """
    group_field = ""
    count_div_cols: List[str] = []
    for col in computed_columns:
        if col.get("operation") == "count_division":
            group_field = col.get("group_by", "account_name") or "account_name"
            count_div_cols.append(col["name"])

    if not group_field:
        return flat_rows

    groups: Dict[str, Dict[str, Any]] = {}
    group_counts: Dict[str, int] = {}

    for row in flat_rows:
        gk = str(row.get(group_field, "?"))
        group_counts[gk] = group_counts.get(gk, 0) + 1
        if gk not in groups:
            groups[gk] = {
                group_field: gk,
                "mcc_name": row.get("mcc_name", ""),
            }
            # Copiar los valores de las columnas calculadas (ya calculados)
            for col_name in count_div_cols:
                groups[gk][col_name] = row.get(col_name, 0.0)

        # Sumar campos numéricos
        target = groups[gk]
        for k, v in row.items():
            if k in (group_field, "mcc_name", "account_name") or k in count_div_cols:
                continue
            if "resource_name" in k or "placement" in k:
                continue
            try:
                num = float(v)
                target[k] = float(target.get(k, 0.0)) + num
            except (ValueError, TypeError):
                pass

    # Añadir conteo de placements como columna
    result = []
    for gk, row in groups.items():
        row["Nº Placements"] = group_counts[gk]
        result.append(row)

    return result


def _aggregate_by_mcc(flat_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Agrega filas a nivel de MCC, sumando campos numéricos."""
    by_mcc: Dict[str, Dict[str, Any]] = {}
    for row in flat_rows:
        mcc = str(row.get("mcc_name", "Desconocido"))
        if mcc not in by_mcc:
            by_mcc[mcc] = {"mcc_name": mcc}
        target = by_mcc[mcc]
        for k, v in row.items():
            if k in ("mcc_name", "account_name"):
                continue
            if "resource_name" in k:
                continue
            try:
                num = float(v)
                target[k] = float(target.get(k, 0.0)) + num
            except (ValueError, TypeError):
                pass
    return list(by_mcc.values())


def _sort_value(row: Dict[str, Any], field: str) -> float:
    val = row.get(field, 0)
    try:
        return float(val)
    except (ValueError, TypeError):
        return 0.0


def _pick_headers(
    flat_rows: List[Dict[str, Any]],
    group_by_mcc: bool,
    extra_keys: List[str],
) -> List[str]:
    """Elige y ordena las columnas a mostrar."""
    all_keys: set[str] = set()
    for row in flat_rows:
        all_keys.update(row.keys())

    skip = {"account_name"} if group_by_mcc else set()
    skip.update(k for k in all_keys if "resource_name" in k)

    label_keys = []
    metric_keys = []
    for k in sorted(all_keys - skip):
        if k in extra_keys:
            continue
        if k.startswith("metrics."):
            metric_keys.append(k)
        elif k in ("mcc_name", "account_name"):
            continue
        else:
            label_keys.append(k)

    prefix = ["mcc_name"] if group_by_mcc else []
    if not group_by_mcc and "account_name" in all_keys:
        prefix = ["account_name", "mcc_name"] if len(set(r.get("mcc_name", "") for r in flat_rows)) > 1 else ["account_name"]

    return prefix + label_keys + metric_keys + extra_keys


# --- Legacy functions (backward compat) ---

def format_results_as_table(results: List[Dict[str, Any]], max_rows: int = 20) -> str:
    if not results:
        return "Sin resultados."
    flat_rows = [_flatten_dict(r) for r in results]
    all_keys: set[str] = set()
    for row in flat_rows:
        all_keys.update(row.keys())
    headers = sorted(k for k in all_keys if "resource_name" not in k)
    table_rows = [
        [_fmt_cell(h, row.get(h, "")) for h in headers]
        for row in flat_rows[:max_rows]
    ]
    table = _build_table(headers, table_rows)
    if len(results) > max_rows:
        table += f"\n\n(Primeras {max_rows} de {len(results)} filas)"
    return table


def format_multi_account_results(
    all_results: List[Tuple[str, str, str, List[Dict[str, Any]], str]],
    max_rows_per_account: int = 5,
    sort_desc: bool = True,
    force_combined_table: bool = False,
    group_by_mcc: bool = False,
) -> str:
    """Legacy — usa format_query_results con un QueryPlan."""
    from claude_gaql import QueryPlan

    plan = QueryPlan(
        gaql="",
        group_by_mcc=group_by_mcc,
        sort_field="metrics.cost_micros",
        sort_order="desc" if sort_desc else "asc",
    )
    return format_query_results(all_results, plan)
