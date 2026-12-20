"""Bridge to the WebView2 already hosted by pyRevit 7's output window."""
import io
import json
import os
import re
import uuid


def encode(value):
    # IronPython's ensure_ascii=True tries to decode .NET text as UTF-8 bytes.
    def escape(match):
        code = ord(match.group())
        if code > 0xffff:
            code -= 0x10000
            return u"\\u{0:04x}\\u{1:04x}".format(0xd800 + (code >> 10), 0xdc00 + (code & 1023))
        return u"\\u{0:04x}".format(code)
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return re.sub(u"[<]|[^\\x00-\\x7e]", escape, raw)


def parse_request(raw, token):
    message = json.loads(raw)
    if not isinstance(message, dict) or message.get("token") != token:
        raise ValueError("Unknown Circuit Hub session.")
    action, kind, ids = (message.get(key) for key in ("action", "kind", "ids"))
    if not isinstance(ids, list):
        raise ValueError("Expected row IDs.")
    if not ids and action in ("refresh", "locate", "editor"):
        return action, "", []
    if (not ids or kind not in ("panel", "circuit", "fixture")
            or action not in ("select", "show", "rename", "move", "editor")
            or (action == "rename" and kind == "fixture")
            or (action == "move" and kind != "circuit")):
        raise ValueError("Invalid Circuit Hub command.")
    if any(not isinstance(x, (str, type(u""))) or not x.isdigit() or len(x) > 19 for x in ids):
        raise ValueError("Invalid row ID.")
    values = [int(x) for x in ids]
    if len(set(values)) != len(values):
        raise ValueError("Duplicate row ID.")
    if action == "rename":
        changes = message.get("changes")
        if (not isinstance(changes, list) or len(changes) != len(values)
                or any(not isinstance(pair, list) or len(pair) != 2
                       or not all(isinstance(name, (str, type(u""))) for name in pair)
                       for pair in changes)):
            raise ValueError("Invalid rename preview.")
        return action, kind, values, changes
    return action, kind, values


def browser_in(window):
    from System.Windows import LogicalTreeHelper, DependencyObject
    pending = [window.Content]
    while pending:
        child = pending.pop()
        if child.GetType().FullName == "Microsoft.Web.WebView2.Wpf.WebView2":
            return child
        pending.extend(x for x in LogicalTreeHelper.GetChildren(child)
                       if isinstance(x, DependencyObject))
    raise RuntimeError("This output window does not expose WebView2.")


class Explorer(object):
    def __init__(self, output, owner):
        self.output = output
        self.owner = owner
        self.token = uuid.uuid4().hex
        self.window = output.window
        self.browser = None

    def open(self, data):
        def read(name):
            path = os.path.join(os.path.dirname(os.path.dirname(__file__)), name)
            with io.open(path, encoding="utf-8") as asset:
                return asset.read()

        self.output.set_title(u"Circuit Hub  |  " + data["document"])
        self.output.set_width(1360)
        self.output.set_height(850)
        self.output.add_style(read("app.css"))
        data["token"] = self.token
        self.output.inject_script(u"window.hubData=" + encode(data) + u";\n" + read("app.js"), body=True)
        browser = browser_in(self.window)
        core = browser.CoreWebView2
        if not core or not core.Settings.IsWebMessageEnabled:
            raise RuntimeError("WebView2 messaging is unavailable.")
        if self.window.RunJavaScript("typeof window.hubUpdate === 'function'") != "true":
            raise RuntimeError("The HTML workspace did not finish loading.")
        self.source = core.Source
        browser.WebMessageReceived += self.receive
        self.browser = browser
        self.window.Closed += self.on_closed
        self.output.show()

    def receive(self, sender, args):
        if self.owner.closed or args.Source != self.source:
            return
        try:
            command = parse_request(args.TryGetWebMessageAsString(), self.token)
        except (ValueError, TypeError, OverflowError):
            self.status("Invalid request. Reopen Circuit Hub.")
            return
        self.owner.queue_web_command(*command)

    def send(self, function, value):
        if self.browser is not None:
            core = self.browser.CoreWebView2
            if core and core.Source == self.source:
                core.ExecuteScriptAsync("window.{0} && window.{0}({1});".format(function, encode(value)))

    def update(self, data):
        data["token"] = self.token
        self.send("hubUpdate", data)

    def status(self, message):
        self.send("hubStatus", message)

    def on_closed(self, sender, args):
        self.window.Closed -= self.on_closed
        self.owner.web = None
        if self.browser is not None:
            self.browser.WebMessageReceived -= self.receive
            self.browser = None
        if not self.owner.closed and not self.owner.IsVisible:
            self.owner.Close()
