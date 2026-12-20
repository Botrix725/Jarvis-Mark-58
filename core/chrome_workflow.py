"""Ordered browser actions in the user's foreground Chrome window on Windows."""

import re
import sys
import threading
import time
from urllib.parse import parse_qs, quote_plus, urlsplit

from core import outcome, screenact, screenview

_ACTIONS = {"new_tab", "search", "click_first_result", "click_first_link",
            "click_link", "scroll", "open_link"}
_STOP_TEXT = (
    "unusual traffic from your computer network",
    "our systems have detected unusual traffic",
    "checking your browser before accessing",
    "verify you are human",
    "verify you're human",
    "verifying your request",
)
_lock = threading.Lock()


def _web_address(value: str):
    url = urlsplit(value if "://" in value else f"https://{value}")
    if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password:
        raise ValueError("I need a complete HTTP or HTTPS address.")
    return url


def _address(view):
    for el in view.elements:
        if el.role == "edit" and el.name == "Address and search bar" and el.value:
            try:
                return _web_address(el.value)
            except ValueError:
                break
    return None


def _same_page(actual, wanted) -> bool:
    return bool(actual
                and (actual.hostname or "").removeprefix("www.") == (wanted.hostname or "").removeprefix("www.")
                and actual.port == wanted.port
                and actual.path.rstrip("/") == wanted.path.rstrip("/")
                and all(parse_qs(actual.query).get(key) == values
                        for key, values in parse_qs(wanted.query).items())
                and (not wanted.fragment or actual.fragment == wanted.fragment))


def _view(hwnd: int):
    view = screenview.look(allow_ocr=False)
    if view.app.lower() != "chrome.exe" or screenact._front_hwnd() != hwnd:
        raise RuntimeError("Chrome lost focus. I stopped the sequence.")
    address = _address(view)
    if address and (address.hostname or "").removeprefix("www.") in {"google.com", "google.co.in"}:
        if address.path.startswith("/sorry"):
            raise RuntimeError("Google is asking you to verify the search in Chrome.")
    labels = " ".join([view.title, *(el.name for el in view.elements if el.role in ("text", "heading"))]).casefold()
    if any(text in labels for text in _STOP_TEXT):
        raise RuntimeError("The page is asking you to verify the request in Chrome.")
    return view


def _wait_for(hwnd: int, predicate, reason: str):
    deadline = time.monotonic() + 7
    while True:
        view = _view(hwnd)
        match = predicate(view)
        if match:
            return match
        if time.monotonic() >= deadline:
            raise RuntimeError(reason)
        time.sleep(0.25)


def _checked(hwnd: int, call, *args, **kwargs):
    if screenact._front_hwnd() != hwnd:
        raise RuntimeError("Chrome lost focus. I stopped the sequence.")
    result = call(*args, **kwargs)
    if not result.ok:
        raise RuntimeError(result.error)
    return result


def _page_links(view):
    left, top, width, height = view.window_rect
    toolbar_bottom = max((el.top + el.height for el in view.elements
                          if el.role == "edit" and el.name == "Address and search bar"), default=top + 100)
    links = {}
    for el in view.elements:
        x, y = el.center
        if (el.role == "link" and el.enabled and el.name and left <= x < left + width
                and toolbar_bottom < y < top + height
                and not el.name.casefold().startswith(("skip to", "accessibility help", "accessibility feedback"))):
            links.setdefault((el.name, el.rect), el)
    return sorted(links.values(), key=lambda el: (el.top, el.left))


def _first_result(view, search_engines):
    address = _address(view)
    if not address:
        return None
    engine = next((urlsplit(base) for base in search_engines.values()
                   if _same_page(address, urlsplit(base))), None)
    if not engine or not any(parse_qs(address.query).get(name) for name in ("q", "text")):
        return None
    # Search result anchors expose their destination in their accessible names.
    # This excludes navigation links such as Images and citations in an overview.
    for link in _page_links(view):
        match = re.search(r"https?://([^\s/›]+)", link.name)
        if match and match[1].casefold().removeprefix("www.") != (engine.hostname or "").removeprefix("www."):
            return link
    return None


def _named_link(view, label: str):
    links = _page_links(view)
    exact = [link for link in links if screenview.fold(link.name) == screenview.fold(label)]
    matches = exact or [link for link in links if screenview.fold(label) in screenview.fold(link.name)]
    if len(matches) > 1:
        raise RuntimeError(f"Several visible links match {label!r}. Say which one you mean.")
    return matches[0] if matches else None


def _perform(hwnd: int, step: dict, search_engines: dict) -> str:
    action = step["action"]
    view = _view(hwnd)
    if action == "new_tab":
        tabs = [(el.name, el.rect) for el in view.elements if el.role == "tab"]
        _checked(hwnd, screenact.press, "ctrl+t")
        def tab_opened(current):
            current_tabs = [(el.name, el.rect) for el in current.elements if el.role == "tab"]
            return len(current_tabs) > len(tabs) or (
                current_tabs != tabs and current.title != view.title
            )

        _wait_for(hwnd, tab_opened, "Chrome did not confirm that the new tab opened.")
        return "opened a new tab"

    if action in {"search", "open_link"}:
        url = (search_engines[step.get("engine", "google")] + quote_plus(step["query"])
               if action == "search" else step["url"])
        wanted = _web_address(url)
        _checked(hwnd, screenact.press, "ctrl+l")
        _checked(hwnd, screenact.type_text, url)
        _checked(hwnd, screenact.press, "enter")
        _wait_for(hwnd, lambda v: _same_page(_address(v), wanted),
                  "I sent the address to Chrome but could not verify the destination.")
        return f"searched for {step['query']!r}" if action == "search" else "opened the requested address"

    if action == "scroll":
        left, top, width, height = view.window_rect
        x, y = left + width // 2, top + height * 2 // 3
        if width <= 0 or height <= 0 or screenview.pid_at(x, y) != view.pid:
            raise RuntimeError("I could not find an unobstructed part of the Chrome page to scroll.")
        direction = step.get("direction", "down")
        _checked(hwnd, screenact.scroll, direction, int(step.get("amount", 4)),
                 target=screenact.Point(x, y, origin="relative", label="Chrome page"))
        after = _view(hwnd)
        before_links = [(el.name, el.rect) for el in _page_links(view)]
        after_links = [(el.name, el.rect) for el in _page_links(after)]
        if before_links != after_links:
            return f"scrolled {direction}"
        return f"sent a scroll {direction} to the page"

    if action == "click_first_result":
        find_link = lambda v: _first_result(v, search_engines)
    elif action == "click_first_link":
        find_link = lambda v: next(iter(_page_links(v)), None)
    else:
        find_link = lambda v: _named_link(v, step["label"])

    link = _wait_for(hwnd, find_link, "I could not identify the requested link on the visible page.")
    latest = _view(hwnd)
    link = find_link(latest)
    if link is None or screenview.pid_at(*link.center) != latest.pid:
        raise RuntimeError("The link moved or is covered. I stopped before clicking it.")
    before = _address(latest)
    _checked(hwnd, screenact.click, link, expect_process="chrome.exe")
    _wait_for(hwnd, lambda v: (current := _address(v)) and current != before,
              "I clicked the link, but Chrome did not confirm navigation.")
    if action == "click_first_result":
        return "opened the first search result"
    if action == "click_first_link":
        return "opened the first visible link"
    return f"opened the link labeled {step['label']!r}"


def run(steps, search_engines: dict) -> str:
    if sys.platform != "win32":
        return outcome.failed("chrome_workflow", "this workflow requires Chrome on Windows")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 12:
        return outcome.failed("chrome_workflow", "give me between one and twelve browser steps")

    try:
        for step in steps:
            action = step["action"]
            if action not in _ACTIONS:
                raise ValueError("one of the browser steps was not recognized")
            if action == "search":
                if not step["query"].strip() or step.get("engine", "google") not in search_engines:
                    raise ValueError("the search needs a query and a supported search engine")
            if action == "open_link":
                url = step["url"]
                if not url.lower().startswith(("https://", "http://")) or not url.isprintable():
                    raise ValueError("opening a link requires a complete HTTP or HTTPS address")
                _web_address(url)
            if action == "click_link" and not screenview.fold(step["label"]):
                raise ValueError("the link needs its visible label")
            if action == "scroll":
                if step.get("direction", "down") not in {"up", "down"}:
                    raise ValueError("scroll direction must be up or down")
                if not 1 <= int(step.get("amount", 4)) <= 20:
                    raise ValueError("scroll amount must be from 1 to 20 notches")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        return outcome.failed("chrome_workflow", str(exc))

    if not _lock.acquire(blocking=False):
        return outcome.failed("chrome_workflow", "a Chrome workflow is already running")
    completed = []
    try:
        front = screenview._foreground()
        if front[0].lower() != "chrome.exe":
            focused = screenact.focus_app("Google Chrome")
            if not focused.ok:
                raise RuntimeError(f"I could not bring Chrome to the foreground: {focused.error}")
        hwnd = screenact._front_hwnd()
        for step in steps:
            completed.append(_perform(hwnd, step, search_engines))
        return outcome.done("chrome_workflow", completed="; ".join(completed))
    except (RuntimeError, ValueError, TypeError) as exc:
        if completed:
            return (f"Chrome workflow stopped at step {len(completed) + 1}: {exc} "
                    f"Steps already performed: {'; '.join(completed)}.")
        return outcome.failed("chrome_workflow", str(exc))
    finally:
        _lock.release()
