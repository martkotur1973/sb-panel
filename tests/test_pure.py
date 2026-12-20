"""Тесты чистых функций sb-panel (SPEC шаг 5). Без сети и systemd."""
import copy
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_spec = importlib.util.spec_from_file_location("sb_panel_under_test", os.path.join(ROOT, "sb_panel.py"))
P = importlib.util.module_from_spec(_spec)
# serve не вызываем; модуль только загружается
_spec.loader.exec_module(P)


def _install_traffic_stubs():
    """Заглушки grpc/protobuf: QA-venv панели их не ставит, а импорт sb_traffic собирает сообщения."""
    try:
        grpc_spec = importlib.util.find_spec("grpc")
    except ModuleNotFoundError:
        grpc_spec = None
    if grpc_spec is None and "grpc" not in sys.modules:
        grpc = types.ModuleType("grpc")

        def insecure_channel(*_a, **_k):
            ch = types.SimpleNamespace()
            ch.unary_stream = lambda *a, **k: (lambda *aa, **kk: iter(()))
            ch.unary_unary = lambda *a, **k: (lambda *aa, **kk: types.SimpleNamespace(startedAt=0))
            return ch

        grpc.insecure_channel = insecure_channel
        sys.modules["grpc"] = grpc

    try:
        proto_spec = importlib.util.find_spec("google.protobuf")
    except ModuleNotFoundError:
        proto_spec = None
    if proto_spec is not None:
        return

    class _Field:
        def __init__(self):
            self.name = ""
            self.number = 0
            self.type = 0
            self.label = 0
            self.type_name = ""

    class _Repeated:
        def __init__(self, factory):
            self._items = []
            self._factory = factory

        def add(self, **kw):
            item = self._factory()
            for k, v in kw.items():
                setattr(item, k, v)
            self._items.append(item)
            return item

        def __iter__(self):
            return iter(self._items)

    class _MsgDesc:
        def __init__(self, name=""):
            self.name = name
            self.field = _Repeated(_Field)

    class FieldDescriptorProto:
        LABEL_OPTIONAL = 1
        LABEL_REPEATED = 3
        TYPE_STRING = 9
        TYPE_INT64 = 3
        TYPE_INT32 = 5
        TYPE_BOOL = 8
        TYPE_MESSAGE = 11

    class FileDescriptorProto:
        def __init__(self, name="", package="", syntax=""):
            self.name = name
            self.package = package
            self.syntax = syntax
            self.message_type = _Repeated(_MsgDesc)

    class DescriptorPool:
        def __init__(self):
            self._files = []

        def Add(self, fdp):
            self._files.append(fdp)

        def FindMessageTypeByName(self, name):
            short = name.rsplit(".", 1)[-1]
            for fdp in self._files:
                for m in fdp.message_type:
                    if m.name == short:
                        return m
            raise KeyError(name)

    class _DynMsg:
        def __init__(self, **kw):
            self.__dict__.update(kw)

        def SerializeToString(self):
            return b""

        @classmethod
        def FromString(cls, _data):
            return cls()

    class MessageFactory:
        def __init__(self, pool):
            self.pool = pool

        def GetPrototype(self, desc):
            return type(desc.name, (_DynMsg,), {})

    descriptor_pb2 = types.ModuleType("google.protobuf.descriptor_pb2")
    descriptor_pb2.FieldDescriptorProto = FieldDescriptorProto
    descriptor_pb2.FileDescriptorProto = FileDescriptorProto
    descriptor_pool = types.ModuleType("google.protobuf.descriptor_pool")
    descriptor_pool.DescriptorPool = DescriptorPool
    message_factory = types.ModuleType("google.protobuf.message_factory")
    message_factory.MessageFactory = MessageFactory
    # protobuf 3.x: GetMessageClass нет — sb_traffic должен взять GetPrototype через getattr
    google = sys.modules.get("google") or types.ModuleType("google")
    protobuf = types.ModuleType("google.protobuf")
    protobuf.descriptor_pb2 = descriptor_pb2
    protobuf.descriptor_pool = descriptor_pool
    protobuf.message_factory = message_factory
    google.protobuf = protobuf
    sys.modules["google"] = google
    sys.modules["google.protobuf"] = protobuf
    sys.modules["google.protobuf.descriptor_pb2"] = descriptor_pb2
    sys.modules["google.protobuf.descriptor_pool"] = descriptor_pool
    sys.modules["google.protobuf.message_factory"] = message_factory


@patch.dict(sys.modules)
def _load_sb_traffic():
    _install_traffic_stubs()
    path = os.path.join(ROOT, "sb-traffic", "sb_traffic.py")
    spec = importlib.util.spec_from_file_location("sb_traffic_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PasswordHash(unittest.TestCase):
    def test_roundtrip(self):
        h = P.hash_pw("secret-ok")
        self.assertTrue(P.check_pw("secret-ok", h))
        self.assertFalse(P.check_pw("wrong", h))
        self.assertFalse(P.check_pw("secret-ok", "bad"))

    def test_start_pw(self):
        self.assertEqual(P.get_start_pw({"start_password": " abc "}), "abc")
        self.assertEqual(P.get_start_pw({}), "")
        self.assertEqual(P.get_start_pw(None), "")


class Jsonc(unittest.TestCase):
    def test_comments_and_trailing_comma(self):
        text = '{\n  // line\n  "a": 1, /*x*/\n  "b": [2, 3,],\n}\n'
        self.assertEqual(P.parse_jsonc(text), {"a": 1, "b": [2, 3]})

    def test_mask_preserves_offsets(self):
        src = '{"k":1} // tail'
        m = P.mask_jsonc(src)
        self.assertEqual(len(m), len(src))
        self.assertTrue(m.startswith('{"k":1}'))

    def test_jspan_object(self):
        t = P.mask_jsonc('{"u":"x","n":2}')
        node = P.JSpan(t).value()
        self.assertEqual(node["t"], "obj")
        self.assertEqual(P.jget(node, "u")["v"], "x")
        self.assertIsNone(P.jget(node, "missing"))


class ConfHelpers(unittest.TestCase):
    def test_deep_merge(self):
        base = {"a": 1, "b": {"c": 2, "d": 3}}
        over = {"b": {"c": 9}, "e": 4}
        self.assertEqual(P.deep_merge(base, over), {"a": 1, "b": {"c": 9, "d": 3}, "e": 4})

    def test_precheck_re(self):
        self.assertTrue(P.PRECHECK_RE.match("sing-box check -c {config}"))
        self.assertTrue(P.PRECHECK_RE.match("sing-box check -C /etc/sing-box"))
        self.assertFalse(P.PRECHECK_RE.match("rm -rf /"))
        self.assertFalse(P.PRECHECK_RE.match("sing-box run -c {config}"))

    def test_domain_re(self):
        self.assertTrue(P.DOMAIN_RE.match("vpn.example.com"))
        self.assertFalse(P.DOMAIN_RE.match("not a domain"))
        self.assertFalse(P.DOMAIN_RE.match("-bad.com"))

    def test_link_host(self):
        self.assertEqual(P.link_host({"links": {"host": " a.example "}}), "a.example")
        self.assertEqual(P.link_host({"links": {"host": ""}}), "")

    def test_require_http_url(self):
        self.assertEqual(P._require_http_url("https://example.com/x"), "https://example.com/x")
        with self.assertRaises(ValueError):
            P._require_http_url("file:///etc/passwd")
        with self.assertRaises(ValueError):
            P._require_http_url("ftp://x")

    def test_validate_conf_start_password(self):
        c = P.deep_merge(P.DEFAULTS, {
            "listen": "127.0.0.1:8888",
            "start_password": "secret1",
            "auth": {"admin": {"login": "admin", "hash": P.hash_pw("adminpass"), "default": False}},
        })
        self.assertEqual(P.validate_conf(c), [])
        c2 = P.deep_merge(c, {"start_password": "x"})
        self.assertTrue(any("start_password" in e for e in P.validate_conf(c2)))


class BlockMark(unittest.TestCase):
    def test_block_re(self):
        m = P.BLOCK_RE.match("  #sbm-blocked# {\"name\":\"u\"}")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "  ")
        self.assertIn("name", m.group(2))


class PublicPanelCompat(unittest.TestCase):
    def test_version_and_public_defaults(self):
        self.assertEqual(P.VERSION, "1.0.7")
        self.assertEqual(P.PANEL_VERSION, "1.0.7")
        self.assertTrue(P.PANEL)
        self.assertEqual(P.DEFAULTS["listen"], "127.0.0.1:8888")
        self.assertEqual(P.DEFAULTS["base_path"], "")
        self.assertTrue(P.DEFAULTS["nginx_managed"])
        self.assertIn("start_password", P.DEFAULTS)
        self.assertEqual(P.LANGS, ("ru", "en"))

    def test_conf_get_requires_load(self):
        conf = P.Conf(os.path.join(ROOT, "no-such-config.json"))
        with self.assertRaises(RuntimeError):
            conf.get()

    def test_jobs_bound_ctx(self):
        jobs = P.Jobs()
        with self.assertRaises(RuntimeError):
            jobs.bound_ctx()
        jobs.ctx = ("conf", "st", "checker", "nt")
        self.assertEqual(jobs.bound_ctx(), ("conf", "st", "checker", "nt"))

    def test_ver_sort_key(self):
        self.assertEqual(P.ver_key("1.14.0"), (1, 14, 0, 1))
        self.assertIsNone(P.ver_key("not-a-version"))
        self.assertEqual(P.ver_sort_key("not-a-version"), (0, 0, 0, 0))
        self.assertEqual(max(["1.9.0", "1.14.0", "1.10.2"], key=P.ver_sort_key), "1.14.0")
        self.assertGreater(P.ver_key("1.14.0"), P.ver_key("1.13.9"))

    def test_users_edit_keeps_indent(self):
        text = (
            '{\n'
            '  "inbounds": [\n'
            '    {\n'
            '      "tag": "in-http",\n'
            '      "users": [\n'
            '        {"name": "alice"}\n'
            '      ]\n'
            '    }\n'
            '  ]\n'
            '}\n'
        )
        out = P.users_edit_text(text, [("in-http", "add", {"name": "bob"})])
        self.assertIn('"name": "bob"', out)
        self.assertIn('"name": "alice"', out)
        parsed = P.parse_jsonc(out)
        names = [u.get("name") for u in parsed["inbounds"][0]["users"]]
        self.assertEqual(names, ["alice", "bob"])


class TrafficCompat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.T = _load_sb_traffic()

    def test_source_ip(self):
        self.assertEqual(self.T.source_ip("192.0.2.1:5678"), "192.0.2.1")
        self.assertEqual(self.T.source_ip("[2001:db8::1]:443"), "2001:db8::1")
        self.assertEqual(self.T.source_ip("::ffff:192.0.2.1"), "192.0.2.1")
        self.assertEqual(self.T.source_ip(""), "")
        self.assertEqual(self.T.source_ip("not-an-ip"), "")

    def test_protobuf3_getprototype_and_metadata_tuple(self):
        self.assertIn("ConnectionEvents", self.T.M)
        self.assertIn("StartedAt", self.T.M)
        client = self.T.APIClient("127.0.0.1:9091", "secret")
        self.assertEqual(client.metadata, (("authorization", "Bearer secret"),))
        self.assertIsInstance(client.metadata, tuple)
        bare = self.T.APIClient("127.0.0.1:9091")
        self.assertIsNone(bare.metadata)

    def test_doc_fallback_for_cli(self):
        with patch.object(self.T, "__doc__", None), patch("sys.stdout"), self.assertRaises(SystemExit) as exit_ctx:
            self.T.main(["--version"])
        self.assertEqual(exit_ctx.exception.code, 0)


_PREP_UNAVAILABLE = "Нет доступа к каталогу состояния"


def _minimal_conf(singbox_path):
    c = copy.deepcopy(P.DEFAULTS)
    c["singbox_config"] = singbox_path
    c["users"] = []
    c["services"] = ["nginx", "sing-box"]
    return c


class _DummyNotifier:
    def notify(self, *args, **kwargs):
        pass


class _DictConf:
    def __init__(self, data):
        self._data = data

    def get(self):
        return copy.deepcopy(self._data)


class StateDirRegression(unittest.TestCase):
    """Сбои проверки и каталога состояния обрабатываются независимо."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="sbp-state-")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(setattr, P, "STATE_DIR", P.STATE_DIR)
        P.STATE_DIR = os.path.join(self.tmp.name, "state")
        path = os.path.join(self.tmp.name, "singbox.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"inbounds": []}, f)
        self.c = _minimal_conf(path)
        self.conf = _DictConf(self.c)
        self.st = P.State(_DummyNotifier())
        self.checker = P.Checker(self.conf, self.st)

    @staticmethod
    def _disk_stub():
        return {
            "os": "test",
            "kernel": "0",
            "arch": "test",
            "uptime": 0,
            "disk": {"pct": 12.0, "total_gb": 1.0, "free_gb": 0.5},
            "reboot": False,
        }

    def test_check_config_oserror_returns_prep_message(self):
        exc = PermissionError(13, "Permission denied", P.STATE_DIR)
        with mock.patch.object(P, "check_args", side_effect=exc):
            try:
                ok, text, cmd = P.check_config(self.c)
            except (OSError, PermissionError) as e:
                self.fail(f"check_config не должен пробрасывать {type(e).__name__}: {e}")
        self.assertIsNone(ok)
        self.assertEqual(text, P._CFGCHECK_FAILED)
        self.assertEqual(cmd, "")

    def test_state_failure_does_not_mask_invalid_config(self):
        with mock.patch.object(P, "sysinfo", return_value=self._disk_stub()), \
                mock.patch.object(P, "sb_version", return_value="1.14.0"), \
                mock.patch.object(P, "probe_state_dir", return_value=OSError(28, "full")), \
                mock.patch.object(P, "check_config", return_value=(False, "invalid", "check")):
            self.checker.check_info(self.c)
        self.assertIs(self.st.info["cfgcheck"]["ok"], False)
        self.assertIn("config", self.st.problems)
        self.assertIn("state_dir", self.st.problems)

    def test_check_info_keeps_sysdata_when_check_config_unavailable(self):
        cfg_text = _PREP_UNAVAILABLE
        with mock.patch.object(P, "sysinfo", return_value=self._disk_stub()):
            with mock.patch.object(P, "sb_version", return_value="1.14.0"):
                with mock.patch.object(P, "check_config", return_value=(None, cfg_text, "")):
                    self.checker.check_info(self.c)
        self.assertIsNotNone(self.st.info)
        self.assertEqual(self.st.info.get("sbver"), "1.14.0")
        self.assertIn("disk", self.st.info)
        ck = self.st.info.get("cfgcheck") or {}
        self.assertIsNone(ck.get("ok"))
        self.assertEqual(ck.get("error"), "state_unavailable")
        self.assertEqual(ck.get("text"), cfg_text[-1500:])
        self.assertIn("state_dir", self.st.problems)
        with mock.patch.object(P, "sysinfo", return_value=self._disk_stub()):
            with mock.patch.object(P, "sb_version", return_value="1.14.0"):
                with mock.patch.object(P, "check_config", return_value=(True, "конфиг в порядке", "cmd")):
                    self.checker.check_info(self.c)
        self.assertNotIn("state_dir", self.st.problems)
        self.assertFalse(getattr(self.st, "state_error", ""))

    def test_check_info_survives_check_config_permission_error(self):
        with mock.patch.object(P, "sysinfo", return_value=self._disk_stub()):
            with mock.patch.object(P, "sb_version", return_value="1.14.0"):
                with mock.patch.object(
                    P,
                    "check_config",
                    side_effect=PermissionError(13, "denied", P.STATE_DIR),
                ):
                    try:
                        self.checker.check_info(self.c)
                    except (OSError, PermissionError) as e:
                        self.fail(f"check_info не должен пробрасывать {type(e).__name__}: {e}")
        self.assertIsNotNone(self.st.info)
        self.assertIn("sbver", self.st.info)
        self.assertIn("disk", self.st.info)
        ck = self.st.info.get("cfgcheck") or {}
        self.assertIsNone(ck.get("ok"))
        self.assertEqual(ck.get("error"), "state_unavailable")

    def test_cfgcheck_text_not_raw_config_body(self):
        secret = '{"password":"TOP_SECRET_LEAK","inbounds":[]}'
        with open(self.c["singbox_config"], "w", encoding="utf-8") as f:
            f.write(secret)
        with mock.patch.object(P, "sysinfo", return_value=self._disk_stub()):
            with mock.patch.object(P, "sb_version", return_value="1.14.0"):
                with mock.patch.object(P, "check_config", return_value=(False, secret, "sing-box check -c x")):
                    self.checker.check_info(self.c)
        ck = self.st.info.get("cfgcheck") or {}
        text = ck.get("text") or ""
        self.assertNotIn("TOP_SECRET_LEAK", text)
        self.assertEqual(text, P._CFGCHECK_HIDDEN)


class StateSaveRegression(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="sbp-save-")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(setattr, P, "STATE_DIR", P.STATE_DIR)
        P.STATE_DIR = self.tmp.name
        self.st = P.State(_DummyNotifier())
        self.st.apt = {"t": 0}
        self.st.latest = {}
        self.st.notified = {}

    def test_save_oserror_sets_and_clears_state_dir(self):
        exc = PermissionError(13, "Permission denied", os.path.join(P.STATE_DIR, "state.json"))
        with mock.patch.object(P, "write_json_atomic", side_effect=exc):
            with self.assertLogs(P.log, level="ERROR") as log_ctx:
                self.st.save()
                self.st.save()
        self.assertEqual(len(log_ctx.output), 1)
        self.assertTrue(getattr(self.st, "state_error", ""))
        self.assertIn("state_dir", self.st.problems)
        self.assertIn("state.json", "\n".join(log_ctx.output))
        with mock.patch.object(P, "write_json_atomic") as wja:
            self.st.save()
            wja.assert_called_once()
        self.assertNotIn("state_dir", self.st.problems)
        self.assertFalse(getattr(self.st, "state_error", ""))


class JobRefreshRegression(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="sbp-job-")
        self.addCleanup(self.tmp.cleanup)
        path = os.path.join(self.tmp.name, "singbox.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"inbounds": []}, f)
        self.c = _minimal_conf(path)
        self.conf = _DictConf(self.c)
        self.st = P.State(_DummyNotifier())
        self.st.info = None
        self.checker = P.Checker(self.conf, self.st)
        self._prev_ctx = P.JOBS.ctx
        P.JOBS.ctx = (self.conf, self.st, self.checker, _DummyNotifier())

    def tearDown(self):
        P.JOBS.ctx = self._prev_ctx

    def test_job_refresh_when_info_none_returns_warn(self):
        job = {"log": []}

        def noop(*_a, **_k):
            return None

        with mock.patch.object(self.checker, "check_latest", noop):
            with mock.patch.object(self.checker, "check_apt", noop):
                with mock.patch.object(self.checker, "check_services", noop):
                    with mock.patch.object(self.checker, "check_clash", noop):
                        with mock.patch.object(self.checker, "check_info", noop):
                            with mock.patch.object(
                                P, "get_traffic", return_value={"ok": False, "data": None, "ts": 0}
                            ):
                                try:
                                    res = P.job_refresh(job, self.c)
                                except TypeError as e:
                                    self.fail(f"job_refresh не должен падать при st.info is None: {e}")
        self.assertEqual(res, "warn")


class BuildStatusRegression(unittest.TestCase):
    def setUp(self):
        path = os.path.join(tempfile.gettempdir(), "sbp-build-status-singbox.json")
        self.c = _minimal_conf(path)
        self.conf = _DictConf(self.c)
        self.st = P.State(_DummyNotifier())
        self.st.state_error = P.state_dir_problem_msg()
        self.st.info = {
            "t": 1,
            "sbver": "1.14.0",
            "disk": {"pct": 10.0, "total_gb": 1.0, "free_gb": 0.9},
            "cfgcheck": {
                "ok": None,
                "text": "нет доступа",
                "cmd": "",
                "t": 1,
                "error": "state_unavailable",
            },
        }
        self.st.latest = {}
        self.st.apt = {}

    def test_admin_sees_cfgcheck_and_state_error(self):
        with mock.patch.object(P, "get_traffic", return_value={"ok": False, "data": None, "ts": 0}):
            out = P.build_status(self.conf, self.st, {"role": "admin", "login": "admin"})
        info = out.get("info") or {}
        self.assertIn("cfgcheck", info)
        self.assertEqual(info["cfgcheck"].get("error"), "state_unavailable")
        self.assertEqual(info.get("state_error"), P.state_dir_problem_msg())

    def test_user_hides_cfgcheck_and_state_error(self):
        with mock.patch.object(P, "get_traffic", return_value={"ok": False, "data": None, "ts": 0}):
            out = P.build_status(self.conf, self.st, {"role": "user", "login": "alice"})
        info = out.get("info") or {}
        self.assertNotIn("cfgcheck", info)
        self.assertNotIn("state_error", info)
        self.assertNotIn("config", info)


if __name__ == "__main__":
    unittest.main()
