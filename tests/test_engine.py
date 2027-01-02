"""Unit tests for the typing logic, with the OS bits faked out.
Run:  .venv\\Scripts\\python -m pytest tests -q   (or just python tests\\test_engine.py)"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ghosttext import win32 as w  # noqa: E402
from ghosttext.autocorrect import AutoCorrect  # noqa: E402
from ghosttext.completer import clean_completion, split_for_healing  # noqa: E402
from ghosttext.engine import Engine  # noqa: E402

_AC = AutoCorrect()


class FakeOverlay:
    visible = False
    hwnd = None
    on_show = None

    def hide_now(self):
        self.visible = False

    def hide(self):
        self.visible = False

    def show(self, *a):
        pass


class FakeInjector:
    busy = False

    def __init__(self):
        self.sent = []

    def submit(self, text, backspaces):
        self.sent.append((text, backspaces))


class FakeConfig(dict):
    def __init__(self):
        super().__init__(enabled=True, autocomplete=True, autocorrect=True, debounce_ms=0,
                         ignored_words=[], excluded_apps=[], type_delay_ms=12)

    def __setitem__(self, k, v):
        dict.__setitem__(self, k, v)


class FakeModel:
    ready = False


def make_engine():
    e = Engine(FakeConfig(), FakeOverlay(), FakeModel())
    e.autocorrect = _AC
    e.injector = FakeInjector()
    e._check_focus = lambda: None
    e.worker.schedule = lambda *a: None
    return e


class Key:
    def __init__(self, vk):
        self.vkCode, self.scanCode, self.flags, self.dwExtraInfo = vk, 0, 0, 0


def type_into(e, text):
    """Feed characters through the hook logic; mimic the app applying our injections."""
    screen = ""
    for ch in text:
        before = len(e.injector.sent)
        if ch == "\n":
            vk = w.VK_RETURN
        elif ch == " ":
            vk = w.VK_SPACE
        else:
            vk = w.VK_PACKET
        k = Key(vk)
        if vk == w.VK_PACKET:
            k.scanCode = ord(ch)
        swallowed = e._on_key(w.WM_KEYDOWN, k)
        e._on_key(w.WM_KEYUP, k)
        if not swallowed:
            screen += ch
        for text_, bs in e.injector.sent[before:]:
            screen = screen[:len(screen) - bs] + text_
    return screen


def backspace(e, screen):
    before = len(e.injector.sent)
    k = Key(w.VK_BACK)
    if not e._on_key(w.WM_KEYDOWN, k):
        screen = screen[:-1]
    e._on_key(w.WM_KEYUP, k)
    for text_, bs in e.injector.sent[before:]:
        screen = screen[:len(screen) - bs] + text_
    return screen


def test_autocorrect_sentence():
    e = make_engine()
    out = type_into(e, "i think teh quick brwon fox is realy wierd. dont worry ")
    assert out == "I think the quick brown fox is really weird. don't worry ", out
    assert e.buffer == out


def test_leaves_names_urls_and_code_alone():
    e = make_engine()
    out = type_into(e, "see github.com/hardhik and foo_bar or Hardhik ")
    assert out == "see github.com/hardhik and foo_bar or Hardhik ", out


def test_one_backspace_undoes_fix_without_learning_word():
    e = make_engine()
    screen = type_into(e, "hello teh ")
    assert screen == "hello the "
    screen = backspace(e, screen)
    assert screen == "hello teh ", screen
    assert "teh" not in e.autocorrect.ignored
    assert e.config["ignored_words"] == []
    screen += type_into(e, "and teh ")
    assert screen.endswith("teh and the "), screen


def test_backspacing_into_undone_word_does_not_refix_it():
    e = make_engine()
    screen = type_into(e, "hello teh ")
    screen = backspace(e, screen)          # undo -> "hello teh "
    screen = backspace(e, screen)          # remove the space -> "hello teh"
    screen += type_into(e, ", ok ")
    assert screen == "hello teh, ok ", screen


def test_second_undo_of_same_word_learns_it():
    e = make_engine()
    screen = type_into(e, "hello teh ")
    screen = backspace(e, screen)
    screen += type_into(e, "and teh ")
    screen = backspace(e, screen)
    assert screen == "hello teh and teh ", screen
    assert "teh" in e.autocorrect.ignored
    assert e.config["ignored_words"] == ["teh"]
    screen += type_into(e, "teh ")
    assert screen.endswith("teh teh "), screen
    e.autocorrect.ignored.discard("teh")


def test_ghost_accept_with_tab():
    e = make_engine()
    type_into(e, "thanks for your ")
    e.ghost = "help with this"
    k = Key(w.VK_TAB)
    assert e._on_key(w.WM_KEYDOWN, k) is True
    assert e._on_key(w.WM_KEYUP, k) is True  # key-up swallowed too
    assert e.injector.sent[-1] == ("help with this", 0)
    assert e.buffer.endswith("your help with this")
    assert e.ghost is None


def test_typing_through_ghost_keeps_it():
    e = make_engine()
    type_into(e, "see you ")
    e.ghost = "tomorrow"
    type_into(e, "to")
    assert e.ghost == "morrow"
    type_into(e, "x")
    assert e.ghost is None


def test_lowercase_names_left_alone():
    for name in ["priya", "reddy", "kiran", "ravi", "teja", "rahul", "hardhik", "sneha"]:
        assert _AC.correct(name) is None, name


def test_finger_slips_fixed():
    for typo, fix in [("wwter", "water"), ("ooint", "point"), ("thsi", "this"), ("realy", "really"),
                      ("meetign", "meeting"), ("peopel", "people"), ("lazzy", "lazy")]:
        assert _AC.correct(typo) == fix, (typo, _AC.correct(typo))


def test_im_acronym_left_alone():
    assert _AC.correct("im") == "I'm" and _AC.correct("Im", sentence_start=True) == "I'm"
    assert _AC.correct("ive") == "I've"
    assert _AC.correct("IM") is None and _AC.correct("IVE") is None
    assert _AC.correct("DONT") == "DON'T"  # other shouted slips are still fixed


def test_typo_table_fixes_are_real_words():
    # A misspelt replacement in TYPOS would be typed into every app, so each fix (and each
    # word of a multi-word fix like "a lot") must be in the dictionary.
    from ghosttext.autocorrect import TYPOS
    for typo, fix in TYPOS.items():
        if fix is None:
            continue
        for part in fix.split():
            assert _AC.is_known(part.lower()), (typo, fix)
        assert typo == typo.lower(), typo  # correct() looks words up lowercased


def test_clean_completion():
    assert clean_completion("I am going to the ", " store to buy milk. Then home") == "store to buy milk."
    assert clean_completion("Thanks for your hel", "p with the project.") == "p with the project."
    assert clean_completion("ok", "\n\nfoo") is None
    assert clean_completion("Let me know if", " you have any questions or concer", 4, truncated=True) == " you have any questions"


def test_clean_completion_keeps_abbreviations():
    # "Dr." and "e.g." don't end the sentence, so the suggestion isn't cut to one word.
    assert clean_completion("I have an appointment with ", " Dr. Rao tomorrow. See you") == "Dr. Rao tomorrow."
    assert clean_completion("bring snacks, ", " e.g. chips and juice. Thanks") == "e.g. chips and juice."
    assert clean_completion("an appointment with D", "r. Rao at noon. Ok") == "r. Rao at noon."
    assert clean_completion("see ", " you soon. No worries") == "you soon."


def test_split_for_healing_backs_up_to_a_whole_word():
    assert split_for_healing("thanks for your hel") == ("thanks for your", " hel")
    assert split_for_healing("see you ") == ("see you", " ")
    assert split_for_healing("see you  ") == ("see you", "  ")  # prompt never ends in a space
    assert split_for_healing("my résu") == ("my", " résu")  # not "my ré" + "su"
    assert split_for_healing("naïve") == ("naïve", "")  # nothing before the word to keep
    assert split_for_healing("don't wor") == ("don't", " wor")
    assert split_for_healing("x_y") == ("x_", "y")  # "_" is not part of a word


def test_broken_config_is_kept_not_overwritten():
    import json
    import tempfile
    from pathlib import Path
    from ghosttext import config as cfgmod
    old = cfgmod.APP_DIR, cfgmod.CONFIG_PATH
    with tempfile.TemporaryDirectory() as d:
        cfgmod.APP_DIR, cfgmod.CONFIG_PATH = Path(d), Path(d) / "config.json"
        try:
            cfgmod.CONFIG_PATH.write_text('{"max_words": 9,}', encoding="utf-8")  # trailing comma
            c = cfgmod.Config()
            assert c["max_words"] == cfgmod.DEFAULTS["max_words"]
            c["max_words"] = 7  # saving a setting must not destroy the user's edits
            assert (Path(d) / "config.json.bad").read_text(encoding="utf-8") == '{"max_words": 9,}'
            assert json.loads(cfgmod.CONFIG_PATH.read_text(encoding="utf-8"))["max_words"] == 7
        finally:
            cfgmod.APP_DIR, cfgmod.CONFIG_PATH = old


def test_config_value_of_wrong_type_falls_back_to_default():
    import json
    import tempfile
    from pathlib import Path
    from ghosttext import config as cfgmod
    old = cfgmod.APP_DIR, cfgmod.CONFIG_PATH
    with tempfile.TemporaryDirectory() as d:
        cfgmod.APP_DIR, cfgmod.CONFIG_PATH = Path(d), Path(d) / "config.json"
        try:
            cfgmod.CONFIG_PATH.write_text(json.dumps({
                "debounce_ms": "300", "autocorrect": "no", "excluded_apps": "Code.exe",
                "min_token_logprob": -3, "max_words": 4, "my_own_key": [1],
            }), encoding="utf-8")
            c = cfgmod.Config()
            assert c["debounce_ms"] == cfgmod.DEFAULTS["debounce_ms"]
            assert c["autocorrect"] is True
            assert c["excluded_apps"] == cfgmod.DEFAULTS["excluded_apps"]
            assert c["min_token_logprob"] == -3  # an int is fine for a float setting
            assert c["max_words"] == 4
            assert c["my_own_key"] == [1]  # unknown keys are kept as they are
        finally:
            cfgmod.APP_DIR, cfgmod.CONFIG_PATH = old


def test_config_out_of_range_numbers_fall_back_to_default():
    import json
    import tempfile
    from pathlib import Path
    from ghosttext import config as cfgmod
    old = cfgmod.APP_DIR, cfgmod.CONFIG_PATH
    with tempfile.TemporaryDirectory() as d:
        cfgmod.APP_DIR, cfgmod.CONFIG_PATH = Path(d), Path(d) / "config.json"
        try:
            cfgmod.CONFIG_PATH.write_text(json.dumps({
                "server_port": 70000, "max_words": 0, "debounce_ms": -50,
                "min_token_logprob": float("nan"), "min_total_logprob": 1.5,
                "type_delay_ms": 0, "context_chars": 300,
            }), encoding="utf-8")
            c = cfgmod.Config()
            for key in ("server_port", "max_words", "debounce_ms", "min_token_logprob", "min_total_logprob"):
                assert c[key] == cfgmod.DEFAULTS[key], key
            assert c["type_delay_ms"] == 0  # the lowest allowed value is kept
            assert c["context_chars"] == 300
        finally:
            cfgmod.APP_DIR, cfgmod.CONFIG_PATH = old


def test_config_ghost_color_must_be_a_hex_colour():
    import json
    import tempfile
    from pathlib import Path
    from ghosttext import config as cfgmod
    old = cfgmod.APP_DIR, cfgmod.CONFIG_PATH
    with tempfile.TemporaryDirectory() as d:
        cfgmod.APP_DIR, cfgmod.CONFIG_PATH = Path(d), Path(d) / "config.json"
        try:
            for saved, expected in (("#888", "#888888"), ("AABBCC", "#aabbcc"), (" #123456 ", "#123456"),
                                    ("grey", cfgmod.DEFAULTS["ghost_color"]),
                                    ("#12345", cfgmod.DEFAULTS["ghost_color"])):
                cfgmod.CONFIG_PATH.write_text(json.dumps({"ghost_color": saved}), encoding="utf-8")
                assert cfgmod.Config()["ghost_color"] == expected, saved
        finally:
            cfgmod.APP_DIR, cfgmod.CONFIG_PATH = old


def test_config_lists_keep_only_names():
    import json
    import tempfile
    from pathlib import Path
    from ghosttext import config as cfgmod
    old = cfgmod.APP_DIR, cfgmod.CONFIG_PATH
    with tempfile.TemporaryDirectory() as d:
        cfgmod.APP_DIR, cfgmod.CONFIG_PATH = Path(d), Path(d) / "config.json"
        try:
            cfgmod.CONFIG_PATH.write_text(json.dumps({
                "excluded_apps": ["Code.exe", None, 7, "Slack.exe"],
                "ignored_words": ["teh", ["x"]],
            }), encoding="utf-8")
            c = cfgmod.Config()
            assert c["excluded_apps"] == ["Code.exe", "Slack.exe"]
            assert c["ignored_words"] == ["teh"]
            assert c.is_excluded("slack.exe") and not c.is_excluded("notepad.exe")
        finally:
            cfgmod.APP_DIR, cfgmod.CONFIG_PATH = old


def test_model_download_cut_off_is_not_kept():
    # The server promises 1000 bytes, sends 300 and closes; urllib returns them without an
    # error. That file used to become the model, which llama-server then failed to load.
    import http.server
    import tempfile
    import threading
    from pathlib import Path
    from ghosttext import config as cfgmod
    from ghosttext.completer import LocalModel

    class Truncating(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"x" * 300)
            self.close_connection = True

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Truncating)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    old_root = cfgmod.ROOT
    with tempfile.TemporaryDirectory() as d:
        cfgmod.ROOT = Path(d)
        try:
            url = f"http://127.0.0.1:{server.server_port}/model.gguf"
            m = LocalModel({"server_port": 0, "model_url": url})
            assert m._download_model() is None
            assert "model download failed" in m.status
            assert not (Path(d) / "models" / "model.gguf").exists()  # retried on next launch
        finally:
            cfgmod.ROOT = old_root
            server.shutdown()
            server.server_close()


def test_hotkey_needs_a_modifier_and_a_known_key():
    from ghosttext.app import MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, parse_hotkey
    assert parse_hotkey("ctrl+alt+g") == (MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, ord("G"))
    assert parse_hotkey("Ctrl + Shift + 7") == (MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT, ord("7"))
    assert parse_hotkey("alt+space")[1] == 0x20
    assert parse_hotkey("ctrl+alt+f5")[1] == 0x74  # VK_F5
    assert parse_hotkey("ctrl+F12")[1] == 0x7B
    # A bare letter would swallow that letter everywhere; the rest name no key GhostText knows.
    for bad in ["g", "space", "f5", "", None, "ctrl+alt", "ctrl+alt+;", "ctrl-alt-g", "ctrl+g+h",
                "ctrl+f13", "ctrl+é"]:
        assert parse_hotkey(bad)[1] == 0, bad

if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
