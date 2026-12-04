"""SpielerPlus-Login und Abruf der Anwesenheiten."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

PLAYERPLUS_LOGIN_URL = "https://www.spielerplus.de/site/login"
PLAYERPLUS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
    "Upgrade-Insecure-Requests": "1",
}


def fetch_presence(credentials: dict) -> set[str]:
    """Kompatibilitätsfunktion: liest die Zusagen für das nächste Spiel."""
    present, _, _ = fetch_presence_with_opponent(credentials)
    return present


def fetch_presence_with_opponent(credentials: dict) -> tuple[set[str], str | None, str | None]:
    """Liest Zusagen, Gegner und Heim-/Auswärtsstatus des nächsten Spiels."""
    import requests
    from bs4 import BeautifulSoup

    with requests.Session() as session:
        response = _playerplus_login(session, credentials)
        soup = BeautifulSoup(response.text, "html.parser")
        teams = _extract_teams(soup)
        team = _choose_team(teams, credentials)
        if not team:
            raise ValueError("Nach der Anmeldung wurde kein Team gefunden. Bitte SpielerPlus-Team auswählen.")

        switch_url = urljoin(response.url, f"/site/switch-user?id={team['id']}")
        response = session.get(
            switch_url,
            headers=_request_headers(referer=response.url),
            timeout=20,
        )
        _raise_for_status(response, "Teamwechsel")

        event = BeautifulSoup(response.text, "html.parser").find(
            "div", id=re.compile(r"event-game-\d+")
        )
        event_match = re.search(r"event-game-(\d+)", event.get("id", "")) if event else None
        if not event_match:
            raise ValueError("SpielerPlus zeigt derzeit kein kommendes Spiel an.")

        opponent_label = event.select_one(".panel-heading-text .panel-subtitle")
        opponent = opponent_label.get_text(" ", strip=True) if opponent_label else None
        heading = event.select_one(".panel-heading-text .panel-title")
        heading_text = heading.get_text(" ", strip=True).casefold() if heading else ""
        if "auswärt" in heading_text or "auswaert" in heading_text:
            home_away = "auswärts"
        elif "heim" in heading_text:
            home_away = "heim"
        else:
            home_away = None

        participations_url = urljoin(response.url, "/events/ajax-participations")
        response = session.post(
            participations_url,
            headers=_request_headers(referer=response.url, ajax=True),
            timeout=20,
            data={"eventType": "game", "eventId": event_match.group(1)},
        )
        _raise_for_status(response, "Anwesenheitsabruf")
        html = response.json().get("html", "")
        soup = BeautifulSoup(html, "html.parser")
        present = {
            label.get_text(strip=True)
            for item in soup.select("div.list-item")
            if item.find("i", class_="fa-thumbs-up")
            if (label := item.find("div", class_="list-label"))
        }
        return present, opponent or None, home_away


def _extract_teams(soup) -> list[dict[str, str]]:
    """Liest Teams aus der Team-Auswahl nach dem SpielerPlus-Login."""
    teams_by_id = {}
    for link in soup.select('a[href*="switch-user"]'):
        match = re.search(r"[?&]id=(\d+)", link.get("href", ""))
        if not match:
            continue
        name = " ".join(link.get_text(" ", strip=True).split())
        if not name:
            for text in link.find_all_next(string=True, limit=8):
                candidate = " ".join(str(text).split())
                if candidate:
                    name = candidate
                    break
        if not name:
            parent = link.parent
            for _ in range(3):
                if not parent or getattr(parent, "name", None) in {"body", "html"}:
                    break
                name = " ".join(parent.get_text(" ", strip=True).split())
                if name:
                    break
                parent = parent.parent
        team_id = match.group(1)
        if name and (team_id not in teams_by_id or len(name) < len(teams_by_id[team_id]["name"])):
            teams_by_id[team_id] = {"id": team_id, "name": name}
    return list(teams_by_id.values())


def _choose_team(teams: list[dict[str, str]], credentials: dict) -> dict[str, str] | None:
    """Wählt das gespeicherte Team eindeutig über ID oder Namen aus."""
    team_id = str(credentials.get("team_id", ""))
    team_name = " ".join(str(credentials.get("team_name", "")).split()).casefold()
    if team_id:
        selected = next((team for team in teams if team["id"] == team_id), None)
        if selected:
            return selected
    if team_name:
        selected = next((team for team in teams if " ".join(team["name"].split()).casefold() == team_name), None)
        if selected:
            return selected
        raise ValueError(f"Das gespeicherte SpielerPlus-Team „{credentials.get('team_name')}“ wurde nicht gefunden. Bitte Login erneut testen und Team auswählen.")
    return teams[0] if len(teams) == 1 else None


def _request_headers(referer: str, ajax: bool = False) -> dict[str, str]:
    """Ergänzt Browser- und Sitzungsheader für Folgeanfragen."""
    origin = urlsplit(referer)
    headers = {
        **PLAYERPLUS_HEADERS,
        "Referer": referer,
        "Origin": f"{origin.scheme}://{origin.netloc}",
    }
    if ajax:
        headers.update({
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        })
    return headers


def _raise_for_status(response, step: str) -> None:
    import requests

    try:
        response.raise_for_status()
    except requests.HTTPError as error:
        if response.status_code == 403:
            raise RuntimeError(
                f"SpielerPlus hat den Schritt „{step}“ abgewiesen (HTTP 403, {response.url})."
            ) from error
        raise


def _playerplus_login(session, credentials: dict):
    """Meldet eine bestehende HTTP-Session an und gibt die Antwort zurück."""
    from bs4 import BeautifulSoup

    response = session.get(PLAYERPLUS_LOGIN_URL, headers=PLAYERPLUS_HEADERS, timeout=20)
    _raise_for_status(response, "Laden der Login-Seite")
    soup = BeautifulSoup(response.text, "html.parser")
    csrf = soup.find("input", {"name": "_csrf"})
    if not csrf:
        raise ValueError("SpielerPlus hat kein Anmelde-Token geliefert.")

    form = csrf.find_parent("form")
    login_url = urljoin(response.url, form.get("action")) if form and form.get("action") else response.url
    inputs = form.select("input[name]") if form else soup.select("input[name]")
    username = next(
        (field for field in inputs if field.get("name", "").casefold() in {"username", "email", "loginform[email]"}),
        next((field for field in inputs if field.get("type", "").casefold() == "email"), None),
    )
    password = next(
        (field for field in inputs if field.get("type", "").casefold() == "password"),
        next((field for field in inputs if "password" in field.get("name", "").casefold()), None),
    )
    if not username or not password:
        fields = ", ".join(field.get("name", "") for field in inputs if field.get("name"))
        raise ValueError(f"SpielerPlus-Loginformular nicht erkannt. Gefundene Felder: {fields or 'keine'}.")
    form_data = {
        field.get("name"): field.get("value", "")
        for field in inputs
        if field.get("type", "").casefold() == "hidden" and field.get("name")
    }
    form_data[csrf.get("name", "_csrf")] = csrf.get("value", "")
    form_data[username["name"]] = credentials["email"]
    form_data[password["name"]] = credentials["password"]
    response = session.post(
        login_url,
        headers=_request_headers(referer=response.url),
        timeout=20,
        data=form_data,
    )
    _raise_for_status(response, "Absenden der Anmeldung")
    if "site/login" in response.url:
        details = _login_failure_details(response, credentials)
        raise ValueError(f"SpielerPlus hat die Anmeldung nicht bestätigt. {details}")
    return response


def _login_failure_details(response, credentials: dict) -> str:
    """Liefert sichere, begrenzte Hinweise aus der Login-Antwort ohne Formwerte."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(response.text, "html.parser")
    for element in soup(["script", "style", "noscript"]):
        element.decompose()

    messages = []
    selectors = (
        ".help-block", ".errorMessage", ".error-message", ".invalid-feedback",
        ".alert-danger", ".alert-error", ".flash-error", ".form-error",
        ".validation-summary-errors", "[role=alert]",
    )
    for element in soup.select(", ".join(selectors)):
        message = " ".join(element.get_text(" ", strip=True).split())
        if message and message not in messages:
            messages.append(message)

    email = str(credentials.get("email", "")).strip()
    password = str(credentials.get("password", ""))
    safe_messages = []
    for message in messages:
        if email:
            message = re.sub(re.escape(email), "[E-Mail ausgeblendet]", message, flags=re.IGNORECASE)
        if password:
            message = message.replace(password, "[Passwort ausgeblendet]")
        safe_messages.append(message)
    server_message = " | ".join(safe_messages[:3])[:360]
    form_fields = []
    for field in soup.select("form input[name]"):
        name = field.get("name", "")
        if name and name not in form_fields:
            form_fields.append(name)
    path = urlsplit(response.url).path or "/"
    details = f"Antwort: HTTP {response.status_code}, Ziel {path}."
    if server_message:
        details += f" SpielerPlus meldet: {server_message}"
    else:
        details += " SpielerPlus lieferte keine erkennbare Fehlermeldung."
    if form_fields:
        details += f" Login-Formularfelder: {', '.join(form_fields[:8])}."
    return details


def test_playerplus_login(credentials: dict) -> list[dict[str, str]]:
    """Prüft den Login und gibt die auswählbaren Teams zurück."""
    import requests
    from bs4 import BeautifulSoup

    with requests.Session() as session:
        response = _playerplus_login(session, credentials)
        return _extract_teams(BeautifulSoup(response.text, "html.parser"))
