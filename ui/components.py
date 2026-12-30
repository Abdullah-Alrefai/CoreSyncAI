"""Reusable UI building blocks. Native Streamlit (plus Plotly for charts) only."""

from __future__ import annotations

import plotly.graph_objects as go
import streamlit as st
from streamlit.delta_generator import DeltaGenerator

# Fixed colors per macro so they read the same on every page. Checked for
# color-blind safety on the dark theme (all pairs: CVD dE 13.2, normal 19.3).
MACRO_COLORS = {"Protein": "#3B82F6", "Carbs": "#C98500", "Fat": "#D55181"}
# Total calories get their own hue so a calorie chart isn't read as protein.
CALORIE_COLOR = "#199E70"
_TEXT_COLOR = "#E6E8EC"
_MUTED_COLOR = "#9AA3B2"
_GRID_COLOR = "#232937"     # hairline gridlines, one step off the background
_AXIS_COLOR = "#3A4253"     # baseline
_TARGET_COLOR = "#9AA3B2"   # reference lines (targets): neutral, not a series color
_BACKGROUND = "#0E1117"     # used for the 2px gaps between bars


def macro_text(protein_g: float, carbs_g: float, fat_g: float) -> str:
    """Short macro line, e.g. "P 30 g · C 45 g · F 12 g"."""
    return f"P {protein_g:.0f} g · C {carbs_g:.0f} g · F {fat_g:.0f} g"


def plural(n: int, word: str) -> str:
    """Count with its noun: "1 set", "3 sets"."""
    return f"{n} {word}{'' if n == 1 else 's'}"


def section(title: str, caption: str | None = None, *, border: bool = True) -> DeltaGenerator:
    """A titled card. Use as `with section("Title"): ...`."""
    box = st.container(border=border)
    box.subheader(title)
    if caption:
        box.caption(caption)
    return box


def stat_card(label: str, value: str, *, delta: str | None = None,
              delta_color: str = "normal", help: str | None = None,
              caption: str | None = None) -> None:
    """A single number in a bordered card.

    delta_color: "normal" (up is green), "inverse" (down is green) or "off".
    """
    with st.container(border=True):
        st.metric(label, value, delta=delta, delta_color=delta_color, help=help)
        if caption:
            st.caption(caption)


def macro_ring(protein_g: float, carbs_g: float, fat_g: float, *,
               center_label: str | None = None, height: int = 220) -> None:
    """Donut of where the calories come from (protein/carbs 4 kcal/g, fat 9)."""
    kcal = {"Protein": protein_g * 4, "Carbs": carbs_g * 4, "Fat": fat_g * 9}
    grams = {"Protein": protein_g, "Carbs": carbs_g, "Fat": fat_g}
    if sum(kcal.values()) <= 0:
        empty_state("No macro targets yet.")
        return

    names = list(kcal)
    fig = go.Figure(go.Pie(
        labels=names,
        values=[kcal[n] for n in names],
        customdata=[grams[n] for n in names],
        hole=0.68,
        sort=False,
        direction="clockwise",
        marker={"colors": [MACRO_COLORS[n] for n in names], "line": {"width": 0}},
        texttemplate="%{percent:.0%}",
        textfont={"color": "#FFFFFF", "size": 12},
        hovertemplate="%{label}: %{customdata:.0f} g (%{value:.0f} kcal)<extra></extra>",
    ))
    fig.update_layout(
        height=height,
        margin={"t": 10, "b": 10, "l": 10, "r": 10},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"family": "Inter, sans-serif", "color": _TEXT_COLOR},
        legend={"orientation": "v", "x": 1.0, "y": 0.5, "font": {"color": _MUTED_COLOR}},
        annotations=[{"text": center_label, "showarrow": False,
                      "font": {"size": 16, "color": _TEXT_COLOR}}] if center_label else [],
    )
    st.plotly_chart(fig, config={"displayModeBar": False}, width="stretch")


_DAY_MS = 86_400_000


def _bar_width_ms(days: int, plot_px: int) -> float:
    """Bar width on a date axis: 70% of a day, but never thicker than ~24 px."""
    px_per_day = plot_px / max(days, 1)
    return _DAY_MS * min(0.7, 24 / px_per_day)


def _style_chart(fig: go.Figure, height: int, *, legend: bool) -> None:
    fig.update_layout(
        height=height,
        margin={"t": 36 if legend else 16, "b": 8, "l": 8, "r": 8},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"family": "Inter, sans-serif", "color": _MUTED_COLOR, "size": 12},
        barcornerradius=4,  # rounded top, square at the baseline
        showlegend=legend,
        legend={"orientation": "h", "x": 0, "y": 1.02, "yanchor": "bottom",
                "traceorder": "normal", "font": {"color": _TEXT_COLOR}},
        hoverlabel={"bgcolor": "#1A1F2B", "bordercolor": _AXIS_COLOR,
                    "font": {"color": _TEXT_COLOR, "family": "Inter, sans-serif"}},
    )
    # automargin: make room for the tick labels instead of clipping them.
    fig.update_xaxes(showgrid=False, linecolor=_AXIS_COLOR, tickformat="%b %d",
                     ticks="", fixedrange=True, automargin=True)
    fig.update_yaxes(gridcolor=_GRID_COLOR, gridwidth=1, zeroline=True,
                     zerolinecolor=_AXIS_COLOR, rangemode="tozero", tickformat=",",
                     fixedrange=True, automargin=True)


def daily_bars(dates: list, values: list, *, color: str, unit: str,
               target: float | None = None, target_label: str = "Target",
               height: int = 300, plot_px: int = 900) -> None:
    """One bar per day (None = nothing logged, drawn as a gap) with an optional target line."""
    fig = go.Figure(go.Bar(
        x=dates, y=values, width=_bar_width_ms(len(dates), plot_px),
        marker={"color": color, "line": {"width": 0}},
        hovertemplate=f"%{{x|%a, %b %d}}<br><b>%{{y:,.0f}} {unit}</b><extra></extra>",
    ))
    if target:
        fig.add_hline(y=target, line={"color": _TARGET_COLOR, "width": 1, "dash": "dot"},
                      annotation_text=f"{target_label} {target:,.0f}",
                      annotation_position="top left",
                      annotation_font={"color": _TEXT_COLOR, "size": 11})
    _style_chart(fig, height, legend=False)
    fig.update_yaxes(ticksuffix=f" {unit}" if unit != "kcal" else "")
    if target:  # keep the target line in view even on low days
        top = max([v for v in values if v is not None] + [target])
        fig.update_yaxes(range=[0, top * 1.12])
    st.plotly_chart(fig, config={"displayModeBar": False}, width="stretch")


def macro_kcal_stack(dates: list, protein_g: list, carbs_g: list, fat_g: list, *,
                     height: int = 300, plot_px: int = 900) -> None:
    """Stacked bars: calories from protein, carbs and fat per day."""
    width = _bar_width_ms(len(dates), plot_px)
    fig = go.Figure()
    for name, grams, per_g in (("Protein", protein_g, 4), ("Carbs", carbs_g, 4),
                               ("Fat", fat_g, 9)):
        kcal = [None if g is None else g * per_g for g in grams]
        fig.add_bar(
            name=name, x=dates, y=kcal, width=width, customdata=grams,
            # A 2px line in the background color is the gap between segments.
            marker={"color": MACRO_COLORS[name], "line": {"width": 2, "color": _BACKGROUND}},
            hovertemplate=(f"{name}: %{{customdata:,.0f}} g (%{{y:,.0f}} kcal)"
                           "<extra>%{x|%a, %b %d}</extra>"),
        )
    fig.update_layout(barmode="stack")
    _style_chart(fig, height, legend=True)
    st.plotly_chart(fig, config={"displayModeBar": False}, width="stretch")


def empty_state(message: str, *, hint: str | None = None,
                icon: str = ":material/inbox:") -> None:
    """A friendly placeholder for when there is nothing to show yet."""
    with st.container(border=True):
        st.markdown(f"{icon} **{message}**")
        if hint:
            st.caption(hint)


def entry_row(title: str, *, key: str, subtitle: str | None = None,
              value: str | None = None, deletable: bool = True,
              editable: bool = False) -> str | None:
    """One line in a list (e.g. a weigh-in).

    Returns "edit" or "delete" when one of its buttons was clicked, else None.
    """
    with st.container(border=True):
        widths = [5, 3] + [1] * (editable + deletable)
        text, amount, *actions = st.columns(widths, vertical_alignment="center")
        text.markdown(f"**{title}**")
        if subtitle:
            text.caption(subtitle)
        if value:
            amount.markdown(value)
        if editable and actions.pop(0).button(":material/edit:", key=f"{key}_edit",
                                              help="Edit", type="tertiary"):
            return "edit"
        if deletable and actions.pop(0).button(":material/delete:", key=key,
                                               help="Delete", type="tertiary"):
            return "delete"
    return None


_FLASH_KEY = "_flash_message"


def flash(message: str, icon: str = ":material/check_circle:") -> None:
    """Rerun the app and show `message` as a toast (see show_flash)."""
    st.session_state[_FLASH_KEY] = (message, icon)
    st.rerun()


def show_flash() -> None:
    """Show the message saved by flash(), if any. Call near the top of a page."""
    if saved := st.session_state.pop(_FLASH_KEY, None):
        message, icon = saved
        st.toast(message, icon=icon)
