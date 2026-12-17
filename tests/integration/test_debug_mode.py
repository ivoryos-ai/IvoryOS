import pytest
from werkzeug.debug import DebuggedApplication
from werkzeug.test import EnvironBuilder

from ivoryos import socketio
from ivoryos.server import _debug_pages_only


@pytest.fixture
def debug_pages_only(monkeypatch):
    """Sets up the debugger as run() does in debug mode, and takes it out after the test."""
    sockio_mw = socketio.sockio_mw
    monkeypatch.setattr(sockio_mw, "wsgi_app", sockio_mw.wsgi_app)  # put back afterwards
    return _debug_pages_only("0.0.0.0")


def _call(app, path, **environ_args):
    statuses = []
    environ = EnvironBuilder(path=path, **environ_args).get_environ()
    body = b"".join(app.wsgi_app(environ, lambda status, headers, exc_info=None: statuses.append(status)))
    return statuses[-1], body


def test_a_websocket_that_ends_does_not_reach_the_debugger(app, debug_pages_only, monkeypatch):
    """#224: python-engineio ends a websocket under Werkzeug by raising ConnectionError, which
    Werkzeug drops quietly; the debugger must not catch it first and print its traceback."""
    # Flask does not put its own debugger around the whole app; ours sits behind Socket.IO
    assert debug_pages_only == {"use_debugger": False}
    assert app.wsgi_app is socketio.sockio_mw
    assert isinstance(socketio.sockio_mw.wsgi_app, DebuggedApplication)
    assert "0.0.0.0" in socketio.sockio_mw.wsgi_app.trusted_hosts

    def websocket_ends(environ, start_response):
        raise ConnectionError()

    monkeypatch.setattr(socketio.sockio_mw.engineio_app, "handle_request", websocket_ends)
    with pytest.raises(ConnectionError):
        _call(app, socketio.sockio_mw.engineio_path, query_string="EIO=4&transport=websocket")


def test_a_page_that_fails_still_shows_the_debugger(app, debug_pages_only, monkeypatch):
    prefix = app.config["URL_PREFIX"]
    endpoint, _ = app.url_map.bind("localhost").match(f"{prefix}/auth/login")

    def fails():
        raise ValueError("a real error in a page")

    monkeypatch.setitem(app.view_functions, endpoint, fails)
    status, body = _call(app, f"{prefix}/auth/login")

    assert status.startswith("500")
    assert b"Werkzeug Debugger" in body
    assert b"ValueError: a real error in a page" in body
