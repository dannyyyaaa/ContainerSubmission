"""Единый источник подписей и цветов статусов парка.

CSS (через CSS-переменные в _base.html) и графики берут цвета отсюда.
Контраст текста к кузову не ниже AA.
"""

STATUS_STYLE = {
    "in_use": {"label": "в работе", "body": "#1f7a50", "ink": "#ffffff"},
    "idle": {"label": "простой", "body": "#3d5fbf", "ink": "#ffffff"},
    "repair": {"label": "в ремонте", "body": "#d49a1f", "ink": "#1a1206"},
    "damaged": {"label": "повреждён", "body": "#b8382f", "ink": "#ffffff"},
    "unknown": {"label": "нет данных", "body": "#6b7280", "ink": "#ffffff"},
}

TRUCK_CAB = "#2b2f36"
TRUCK_WINDOW = "#e8ecf3"
