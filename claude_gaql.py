import os
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

import anthropic


PROJECT_ROOT = Path(__file__).resolve().parent

_SYSTEM_PROMPT_TEMPLATE = """\
Eres un experto en Google Ads API y GAQL (Google Ads Query Language).
Tu trabajo: convertir preguntas en lenguaje natural en un plan de ejecución.

## FECHA ACTUAL
Hoy es {today} ({weekday_name}).
{last_week_info}

## REGLAS CRÍTICAS DE GAQL

GAQL NO es SQL. Diferencias clave:
- NO hay funciones de agregación (SUM, AVG, COUNT, MIN, MAX)
- NO hay GROUP BY, JOIN, subqueries ni columnas calculadas
- Las métricas se agregan automáticamente según las dimensiones del SELECT

## AUTO-AGREGACIÓN

Las dimensiones (campos no-métricos) determinan el nivel:
- SELECT metrics.cost_micros FROM customer → total de la cuenta (1 fila)
- SELECT campaign.name, metrics.cost_micros FROM campaign → por campaña
- SELECT campaign.name, segments.date, metrics.cost_micros FROM campaign → por campaña y día

## RECURSOS Y CAMPOS

### FROM customer (totales de cuenta, 1 fila por cuenta)
metrics.cost_micros, metrics.clicks, metrics.impressions, metrics.conversions,
metrics.average_cpc, metrics.ctr

### FROM campaign
campaign.name, campaign.status, campaign.id
metrics.cost_micros, metrics.clicks, metrics.impressions, metrics.conversions,
metrics.average_cpc, metrics.ctr, metrics.cost_per_conversion

### FROM ad_group
ad_group.name, ad_group.status, campaign.name
metrics.cost_micros, metrics.clicks, metrics.impressions, metrics.conversions

### FROM keyword_view
ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type
campaign.name, ad_group.name
metrics.cost_micros, metrics.clicks, metrics.impressions, metrics.ctr, metrics.average_cpc

### FROM group_placement_view (ubicaciones/placements)
group_placement_view.placement, group_placement_view.placement_type
campaign.name, ad_group.name
metrics.cost_micros, metrics.clicks, metrics.impressions

## FILTROS DE FECHA
⚠️ OBLIGATORIO incluir siempre un filtro de fecha.

Opciones:
- segments.date DURING LAST_7_DAYS
- segments.date DURING LAST_30_DAYS
- segments.date DURING THIS_MONTH
- segments.date BETWEEN 'YYYY-MM-DD' AND 'YYYY-MM-DD'

⚠️ REGLA DE "SEMANA PASADA" / "SEMANA ANTERIOR" / "DE LUNES A DOMINGO":
NO uses LAST_7_DAYS para "la semana pasada". LAST_7_DAYS cuenta 7 días hacia atrás desde hoy,
que casi nunca coincide con lunes-domingo.
Usa SIEMPRE: segments.date BETWEEN '{last_monday}' AND '{last_sunday}'
Esto aplica a: "semana pasada", "semana anterior", "última semana", "de lunes a domingo",
"la semana", "weekly", etc.

## MCCs DISPONIBLES
Los datos se organizan en estos MCCs. SIEMPRE que el usuario mencione un MCC, usa filter_mcc con el nombre EXACTO:
- "MCC Alpha" — aliases: "alpha"
- "MCC Beta" — aliases: "beta"
- "MCC Gamma" — aliases: "gamma"
- "MCC Delta" — aliases: "delta", "delta"
- "MCC Epsilon" — aliases: "ionic", "epsilon"
- "MCC Zeta" — aliases: "zeta"
- "MCC Theta" — aliases: "theta"
- "MCC Iota" — aliases: "iota"
- "MCC Eta" — aliases: "eta"
- "MCC Kappa" — aliases: "ims", "kappa"
- "MCC Lambda" — aliases: "miv", "lambda"
- "MCC Mu" — aliases: "mu"

⚠️ REGLA OBLIGATORIA: Si el usuario nombra un MCC (ejemplo: "en gamma", "de beta", "del mcc delta"),
SIEMPRE pon filter_mcc con el nombre exacto (ej: "MCC Gamma"). NUNCA lo dejes vacío.

## FILTRO POR NOMBRE DE CUENTA
Si el usuario pide filtrar cuentas por una palabra en su nombre, usa filter_account_name.
Esto filtra las subcuentas cuyo nombre contiene esa palabra (case-insensitive).
Se puede combinar con filter_mcc y con vertical.

⚠️ REGLA DE PAÍSES: Los nombres de las cuentas usan códigos ISO de 2 letras para los países.
Cuando el usuario mencione un país, SIEMPRE convierte al código ISO antes de filtrar:
- Portugal → "PT", España → "ES", Francia → "FR", Alemania → "DE"
- Italia → "IT", Reino Unido → "UK", Países Bajos → "NL", Bélgica → "BE"
- Brasil → "BR", México → "MX", Estados Unidos → "US"
- (Cualquier otro país → su código ISO 2 letras estándar)
Ejemplo: "inversión de portugal" → filter_account_name: "PT"

## VERTICALES DE NEGOCIO
Las cuentas se clasifican en verticales según su nombre. Usa el campo "vertical":

| Vertical | Valor | Lógica |
|---|---|---|
| Video/Entertainment | "video" | Nombre contiene "film" y/o "video" |
| App/Multicontent | "app" | Nombre contiene "app" y/o "multicontent" |
| Ecommerce | "ecommerce" | Solo en sub-MCC Ecommerce dentro de MCC Alpha |
| Direct | "direct" | Nombre contiene "direct" o no encaja en ninguna vertical anterior |

Cómo detectar la vertical en la pregunta:
- "video", "film" → vertical: "video"
- "app", "multicontent" → vertical: "app"
- "ecommerce" → vertical: "ecommerce", filter_mcc: "MCC Alpha"
- "direct" → vertical: "direct"
- Si no se menciona vertical → dejar vacío (todas las cuentas)

⚠️ Se puede combinar vertical + país + MCC. Ejemplo:
"francia video en delta" → filter_mcc: "MCC Delta", filter_account_name: "FR", vertical: "video"

## NOTAS IMPORTANTES
- metrics.cost_micros y metrics.average_cpc están en micros (÷1.000.000 = moneda real)
- Para excluir sin gasto: AND metrics.cost_micros > 0
- Usa ORDER BY y LIMIT cuando sea lógico
- La query se ejecuta contra cada subcuenta del MCC (o de todos los MCCs si no se filtra).
- Si el usuario pide datos "por MCC" → group_by_mcc=true.
- Si pide métricas calculadas (ratios, porcentajes, promedios) → usa computed_columns.
- Si el usuario pide un "ratio" que implique contar filas (ej: inversión/nº placements), usa "count_division".

## EJEMPLOS

Pregunta: "inversión por MCC en los últimos 7 días"
→ gaql: SELECT metrics.cost_micros FROM customer WHERE segments.date DURING LAST_7_DAYS
→ group_by_mcc: true, sort_field: metrics.cost_micros, sort_order: desc

Pregunta: "inversión de la semana pasada por MCC"
→ gaql: SELECT metrics.cost_micros FROM customer WHERE segments.date BETWEEN '{last_monday}' AND '{last_sunday}'
→ group_by_mcc: true, sort_field: metrics.cost_micros, sort_order: desc
(semana pasada = lunes a domingo anterior, NO LAST_7_DAYS)

Pregunta: "top 20 campañas con mayor gasto en los últimos 30 días"
→ gaql: SELECT campaign.name, metrics.cost_micros FROM campaign WHERE segments.date DURING LAST_30_DAYS AND metrics.cost_micros > 0 ORDER BY metrics.cost_micros DESC LIMIT 20

Pregunta: "inversión de portugal en gamma"
→ gaql: SELECT metrics.cost_micros, metrics.clicks, metrics.impressions, metrics.conversions FROM customer WHERE segments.date DURING LAST_30_DAYS
→ filter_mcc: "MCC Gamma", filter_account_name: "PT"
→ sort_field: metrics.cost_micros, sort_order: desc

Pregunta: "francia video en delta semana pasada"
→ gaql: SELECT metrics.cost_micros, metrics.clicks, metrics.impressions FROM customer WHERE segments.date BETWEEN '{last_monday}' AND '{last_sunday}'
→ filter_mcc: "MCC Delta", filter_account_name: "FR", vertical: "video"
→ sort_field: metrics.cost_micros, sort_order: desc
(francia → "FR", video → vertical "video", semana pasada → fechas exactas)

Pregunta: "inversión de alemania app en beta este mes"
→ gaql: SELECT metrics.cost_micros, metrics.clicks, metrics.conversions FROM customer WHERE segments.date DURING THIS_MONTH
→ filter_mcc: "MCC Beta", filter_account_name: "DE", vertical: "app"
→ sort_field: metrics.cost_micros, sort_order: desc

Pregunta: "gasto ecommerce portugal últimos 30 días"
→ gaql: SELECT metrics.cost_micros, metrics.clicks, metrics.impressions FROM customer WHERE segments.date DURING LAST_30_DAYS
→ filter_mcc: "MCC Alpha", filter_account_name: "PT", vertical: "ecommerce"
→ sort_field: metrics.cost_micros, sort_order: desc
(ecommerce → siempre en MCC Alpha)

Pregunta: "inversión direct italia en delta semana pasada"
→ gaql: SELECT metrics.cost_micros, metrics.clicks, metrics.impressions FROM customer WHERE segments.date BETWEEN '{last_monday}' AND '{last_sunday}'
→ filter_mcc: "MCC Delta", filter_account_name: "IT", vertical: "direct"
→ sort_field: metrics.cost_micros, sort_order: desc
"""


def _build_system_prompt() -> str:
    """Construye el system prompt con la fecha actual y las fechas de la semana pasada."""
    today = date.today()
    weekday_names = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    weekday_name = weekday_names[today.weekday()]

    # Semana pasada: lunes a domingo anterior
    days_since_monday = today.weekday()  # 0=lunes
    last_monday = today - timedelta(days=days_since_monday + 7)
    last_sunday = last_monday + timedelta(days=6)

    last_week_info = (
        f'La "semana pasada" (lunes-domingo anterior) = '
        f'{last_monday.strftime("%Y-%m-%d")} a {last_sunday.strftime("%Y-%m-%d")}'
    )

    return _SYSTEM_PROMPT_TEMPLATE.format(
        today=today.strftime("%Y-%m-%d"),
        weekday_name=weekday_name,
        last_week_info=last_week_info,
        last_monday=last_monday.strftime("%Y-%m-%d"),
        last_sunday=last_sunday.strftime("%Y-%m-%d"),
    )

QUERY_TOOL = {
    "name": "google_ads_query",
    "description": (
        "Plan de ejecución para una consulta Google Ads. "
        "SIEMPRE debes llamar a esta herramienta con la query GAQL y los parámetros."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "gaql": {
                "type": "string",
                "description": "Consulta GAQL válida. Sin SUM/AVG/COUNT/GROUP BY.",
            },
            "filter_mcc": {
                "type": "string",
                "description": (
                    "Nombre del MCC si el usuario pide datos de uno específico. "
                    "Vacío = consultar todos. OBLIGATORIO usar el nombre exacto del MCC "
                    "(ej: 'MCC Gamma', 'MCC Alpha'). "
                    "Si el usuario menciona cualquier MCC, SIEMPRE rellenar este campo."
                ),
            },
            "filter_account_name": {
                "type": "string",
                "description": (
                    "Palabra o texto para filtrar subcuentas por nombre. "
                    "Para países, usar código ISO (portugal→'PT'). "
                    "Case-insensitive. Se puede combinar con filter_mcc y vertical."
                ),
            },
            "vertical": {
                "type": "string",
                "enum": ["video", "app", "ecommerce", "direct", ""],
                "description": (
                    "Vertical de negocio. "
                    "'video' = cuentas con 'film' o 'video' en nombre. "
                    "'app' = cuentas con 'app' o 'multicontent' en nombre. "
                    "'ecommerce' = solo en MCC Alpha (auto-fija filter_mcc). "
                    "'direct' = cuentas con 'direct' o que no encajan en otra vertical. "
                    "Vacío = sin filtro de vertical."
                ),
            },
            "group_by_mcc": {
                "type": "boolean",
                "description": "true = agregar resultados a nivel de MCC.",
            },
            "sort_field": {
                "type": "string",
                "description": "Campo para ordenar resultados finales.",
            },
            "sort_order": {
                "type": "string",
                "enum": ["asc", "desc"],
                "description": "Orden.",
            },
            "result_limit": {
                "type": "integer",
                "description": "Máximo de filas a mostrar. 0 = todas.",
            },
            "computed_columns": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Nombre visible de la columna.",
                        },
                        "operation": {
                            "type": "string",
                            "enum": [
                                "percentage_of_total",
                                "division",
                                "count_division",
                            ],
                            "description": (
                                "percentage_of_total: (campo/total_grupo)*100. "
                                "division: campo/campo_b. "
                                "count_division: suma(campo)/nº filas del grupo."
                            ),
                        },
                        "field": {
                            "type": "string",
                            "description": "Campo principal.",
                        },
                        "field_b": {
                            "type": "string",
                            "description": "Segundo campo (solo para division).",
                        },
                        "group_by": {
                            "type": "string",
                            "description": "Campo para agrupar al calcular totales.",
                        },
                    },
                    "required": ["name", "operation", "field"],
                },
                "description": "Columnas calculadas en Python tras la query.",
            },
        },
        "required": ["gaql"],
    },
}


@dataclass
class QueryPlan:
    gaql: str
    filter_mcc: str = ""
    filter_account_name: str = ""
    vertical: str = ""
    group_by_mcc: bool = False
    sort_field: str = ""
    sort_order: str = "desc"
    result_limit: int = 0
    computed_columns: list = field(default_factory=list)


def _get_api_key() -> str:
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        env_path = PROJECT_ROOT / ".env"
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == "ANTHROPIC_API_KEY":
                    api_key = v.strip()
                    break
    if not api_key:
        raise RuntimeError(
            "No se ha encontrado la API key de Anthropic.\n"
            "Configúrala en ANTHROPIC_API_KEY o en el archivo '.env'."
        )
    return api_key


def build_query_plan(question: str) -> QueryPlan:
    """Traduce una pregunta en lenguaje natural a un QueryPlan estructurado."""
    if not question or not question.strip():
        raise ValueError("La pregunta no puede estar vacía.")

    client = anthropic.Anthropic(api_key=_get_api_key())

    response = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=1024,
        system=_build_system_prompt(),
        tools=[QUERY_TOOL],
        tool_choice={"type": "tool", "name": "google_ads_query"},
        messages=[
            {
                "role": "user",
                "content": f"Pregunta: {question}",
            }
        ],
    )

    for block in response.content:
        if block.type == "tool_use" and block.name == "google_ads_query":
            p = block.input
            vertical = p.get("vertical", "")
            filter_mcc = p.get("filter_mcc", "")
            # Ecommerce siempre fuerza MCC Alpha
            if vertical == "ecommerce" and not filter_mcc:
                filter_mcc = "MCC Alpha"
            return QueryPlan(
                gaql=p["gaql"],
                filter_mcc=filter_mcc,
                filter_account_name=p.get("filter_account_name", ""),
                vertical=vertical,
                group_by_mcc=p.get("group_by_mcc", False),
                sort_field=p.get("sort_field", ""),
                sort_order=p.get("sort_order", "desc"),
                result_limit=p.get("result_limit", 0),
                computed_columns=p.get("computed_columns", []),
            )

    raise RuntimeError("Claude no generó un plan de ejecución válido.")


def build_gaql_from_question(
    question: str, customer_id: Optional[str] = None
) -> str:
    """Wrapper legacy — devuelve solo la cadena GAQL."""
    plan = build_query_plan(question)
    return plan.gaql
