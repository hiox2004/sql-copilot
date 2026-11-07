"""Streamlit UI: type a question, see the answer, the SQL and how it was made.

This is a thin client. It only calls the FastAPI service over HTTP (API_URL), so it never imports
t2sql or psycopg. Display rules live in `view.py` (pure, unit-tested). Run it with:

    streamlit run app/streamlit_app.py
"""

import os
import sys

import pandas as pd
import requests
import streamlit as st

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import view  # noqa: E402  (needs the path line above when launched by `streamlit run`)

API_URL = os.environ.get("API_URL", "http://127.0.0.1:8000").rstrip("/")
EXAMPLES = {
    "Money": [
        "What is our MRR this month?",
        "What was total revenue this month?",
    ],
    "Customers": [
        "How many customers do we have?",
        "Which enterprise customers churned in the last 30 days?",
    ],
    "Product and support": [
        "How many users were active in the last 7 days?",
        "How many open support tickets are there?",
    ],
}


def ask_api(question: str) -> dict:
    """POST the question to the API. Raises requests exceptions when the API is unreachable."""
    response = requests.post(f"{API_URL}/ask", json={"question": question}, timeout=120)
    if response.status_code == 200:
        return response.json()
    if response.status_code == 422:
        raise ValueError("Please type a question of 3 to 500 characters.")
    detail = response.json().get("detail", "The API could not answer right now.")
    raise ValueError(str(detail))


@st.cache_data(ttl=15, show_spinner=False)
def fetch_health() -> dict | None:
    """Cached for 15 s: the API pings the model server on each call."""
    try:
        return requests.get(f"{API_URL}/health", timeout=3).json()
    except (requests.RequestException, ValueError):
        return None


def run_question(question: str) -> None:
    """Ask, then keep the result in session_state so reruns (a click on Download) keep it."""
    try:
        with st.spinner("Writing the query and checking it. This can take several seconds..."):
            result = ask_api(question)
    except requests.ConnectionError:
        st.session_state["problem"] = (
            f"Cannot reach the API at {API_URL}. "
            "Start it with: uvicorn api.main:app --port 8000"
        )
        return
    except requests.Timeout:
        st.session_state["problem"] = "The API took too long to answer. Try again in a moment."
        return
    except (requests.RequestException, ValueError) as exc:
        st.session_state["problem"] = str(exc)
        return
    st.session_state["problem"] = None
    st.session_state["current"] = {"question": question, "result": result}
    st.session_state["history"] = view.history_push(
        st.session_state.get("history", []), question, result
    )
    st.rerun()  # redraw the sidebar so "Recent" already lists this question


def show_status() -> None:
    pills = view.health_pills(fetch_health())
    cols = st.columns(len(pills))
    for col, (label, ok) in zip(cols, pills, strict=True):
        col.markdown(f"{'🟢' if ok else '🔴'} {label}")
    if not all(ok for _, ok in pills):
        st.caption("A red light means that part is not running (see docs/setup.md).")


def show_result(entry: dict) -> None:
    result = entry["result"]
    st.markdown(f"##### {entry['question']}")
    tab_answer, tab_sql, tab_detail = st.tabs(["Answer", "SQL", "Details"])
    with tab_answer:
        if not result["ok"]:
            st.error(result["error"] or "No safe answer was produced.")
        elif view.is_scalar(result):
            label = view.pretty_label(result["columns"][0])
            st.metric(label, view.format_value(result["rows"][0][0]))
        elif result["rows"]:
            frame = pd.DataFrame(result["rows"], columns=result["columns"])
            st.dataframe(frame, hide_index=True, use_container_width=True)
            more = " (more exist; only the first are shown)" if result["truncated"] else ""
            st.caption(f"{len(frame)} rows{more}")
        else:
            st.info("The query ran and returned no rows.")
        if result["ok"] and result["rows"]:
            st.download_button(
                "Download CSV",
                view.rows_to_csv(result["columns"], result["rows"]),
                file_name="answer.csv",
                mime="text/csv",
            )
        if result["assumptions"]:
            st.markdown("**Assumptions the model made**")
            st.markdown("\n".join(f"- {item}" for item in result["assumptions"]))
    with tab_sql:
        if result["sql"]:
            st.code(result["sql"], language="sql")
            st.caption("Checked as a single read-only SELECT before it ran.")
        else:
            st.info("No SQL was produced.")
    with tab_detail:
        st.markdown("\n".join(f"- {line}" for line in view.detail_lines(result)))


st.set_page_config(page_title="SQL Copilot", page_icon="🔎", layout="wide")
st.session_state.setdefault("history", [])
st.session_state.setdefault("current", None)
st.session_state.setdefault("problem", None)

with st.sidebar:
    st.header("Try a question")
    for group, questions in EXAMPLES.items():
        st.caption(group)
        for example in questions:
            if st.button(example, key=f"ex-{example}", use_container_width=True):
                st.session_state["pending"] = example
    if st.session_state["history"]:
        st.divider()
        st.header("Recent")
        for index, item in enumerate(st.session_state["history"]):
            if st.button(item["question"], key=f"hist-{index}", use_container_width=True):
                st.session_state["current"] = item
                st.session_state["problem"] = None

st.title("SQL Copilot")
st.caption("Ask in plain English. One read-only SQL query is written, checked, then run.")
show_status()

with st.form("ask", clear_on_submit=False):
    typed = st.text_input("Your question", placeholder="e.g. Which plan has the most customers?")
    submitted = st.form_submit_button("Ask", type="primary")

question = st.session_state.pop("pending", None)
if not st.session_state.get("link_used"):  # ?q=... runs once, so reruns do not re-ask
    st.session_state["link_used"] = True
    link_question = str(st.query_params.get("q", "")).strip()[:500]
    question = question or link_question or None
if submitted:
    question = typed.strip()
    if not question:
        st.warning("Type a question first.")
        question = None
if question:
    run_question(question)

if st.session_state["problem"]:
    st.error(st.session_state["problem"])
elif st.session_state["current"]:
    show_result(st.session_state["current"])
else:
    st.info("Pick an example on the left or type your own question above.")
