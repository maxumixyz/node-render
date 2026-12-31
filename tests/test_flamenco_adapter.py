import importlib.util
import json
import tempfile
import types
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch


MODULE = Path(__file__).parents[1] / "addon" / "node_render" / "flamenco.py"
SPEC = importlib.util.spec_from_file_location("node_render_flamenco_test", MODULE)
adapter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(adapter)


def make_worker(name, tags=(), status="awake"):
    return {
        "id": str(uuid.uuid4()), "name": name, "status": status, "platform": "windows",
        "supported_task_types": ["blender"], "tags": [{"id": tag} for tag in tags],
    }


class FakeManager(adapter.ManagerClient):
    def __init__(self, workers):
        super().__init__("http://example.invalid:8080/")
        self.records = {worker["id"]: worker for worker in workers}
        self.tags = []
        self.writes = []

    def request(self, method, path, payload=None):
        def copy(value):
            return json.loads(json.dumps(value))

        prefix = "/api/v3/worker-mgt/workers/"
        if method == "GET":
            if path == "/api/v3/worker-mgt/workers":
                return {"workers": [{"id": worker_id} for worker_id in self.records]}
            if path == "/api/v3/worker-mgt/tags":
                return {"tags": copy(self.tags)}
            if path.startswith(prefix):
                return copy(self.records[path[len(prefix):]])
        self.writes.append((method, path, copy(payload)))
        if method == "POST" and path == "/api/v3/worker-mgt/tags":
            tag = dict(payload, id=str(uuid.uuid4()))
            self.tags.append(tag)
            return copy(tag)
        if method == "POST" and path.endswith("/settags"):
            worker_id = path[len(prefix):-len("/settags")]
            self.records[worker_id]["tags"] = [{"id": value} for value in payload["tag_ids"]]
            return None
        raise AssertionError((method, path, payload))


class AdapterTests(unittest.TestCase):
    def test_official_readonly_version_setting_is_verified_not_assigned(self):
        class Settings:
            mode = ""
            autoeval_mode = True

            @property
            def runtime_version(self):
                return "0.4.4"

            def is_property_readonly(self, name):
                return name == "runtime_version"

        class Scene(dict):
            flamenco_job_settings = Settings()

        scene = Scene()
        context = types.SimpleNamespace(scene=scene)
        submit = Mock(return_value={"FINISHED"})
        bpy = types.SimpleNamespace(app=types.SimpleNamespace(background=True),
                                    ops=types.SimpleNamespace(node_render=types.SimpleNamespace(submit_snapshot=submit)))
        values = {"job_name": "Pavilion: Night", "runtime_version": "0.4.4", "mode": "STILL"}
        with patch.dict(adapter.sys.modules, {"bpy": bpy}), patch.object(adapter, "refresh_official"), \
                patch.object(adapter, "_ensure_snapshot_operator"):
            adapter.configure_submission(context, values, "tag-id")
            submit.assert_called_once_with("EXEC_DEFAULT", job_name="Pavilion- Night")
            self.assertEqual("Pavilion: Night", scene.flamenco_job_name)
            self.assertEqual("STILL", scene.flamenco_job_settings.mode)
            self.assertFalse(scene.flamenco_job_settings.autoeval_mode)
            with self.assertRaisesRegex(adapter.IntegrationError, "Manager component"):
                adapter.configure_submission(context, dict(values, runtime_version="old"), "tag-id")

    def test_snapshot_uses_actual_bat_output_and_preserves_shaman_handler(self):
        class Base:
            _save_blendfile = None

            def _on_bat_pack_msg(self, context, message):
                return self.blendfile_on_farm

        class Done:
            def __init__(self, path):
                self.output_path = path

        modules = {"official.operators": types.SimpleNamespace(FLAMENCO_OT_submit_job=Base),
                   "official.bat.interface": types.SimpleNamespace(MsgDone=Done)}
        bpy = types.SimpleNamespace(utils=types.SimpleNamespace(register_class=Mock()))
        with tempfile.TemporaryDirectory() as directory, patch.dict(adapter.sys.modules, {"bpy": bpy}), \
                patch.object(adapter, "official_module", return_value=types.SimpleNamespace(__name__="official")), \
                patch.object(adapter.importlib, "import_module", side_effect=modules.__getitem__), \
                patch.object(adapter, "_snapshot_operator", None):
            packed = Path(directory) / "nested snapshot" / "Pavilion.blend"
            packed.parent.mkdir()
            packed.write_bytes(b"packed scene")
            adapter._ensure_snapshot_operator(None)
            operator = adapter._snapshot_operator()
            operator.blendfile_on_farm = Path(directory) / "Pavilion.blend"
            actual = operator._on_bat_pack_msg(None, Done(packed))
            self.assertEqual(packed.as_posix(), actual.as_posix())
            operator.blendfile_on_farm = None
            self.assertIsNone(operator._on_bat_pack_msg(None, Done("relative/shaman/path")))
            operator.job = types.SimpleNamespace(name="Pavilion: Night/Study")
            self.assertEqual("Pavilion- Night-Study", operator._shaman_checkout_path().as_posix())

    def test_exact_selection_preserves_other_tags_and_reuses_pool(self):
        existing = str(uuid.uuid4())
        a = make_worker("Desktop", [existing])
        b = make_worker("笔记本")
        outsider = make_worker("Third")
        client = FakeManager([a, b, outsider])
        tag_id, _ = client.ensure_selection_tag([a["id"], b["id"]])
        self.assertEqual({existing, tag_id}, {tag["id"] for tag in client.records[a["id"]]["tags"]})
        self.assertEqual([], client.records[outsider["id"]]["tags"])
        client.writes.clear()
        second, _ = client.ensure_selection_tag([b["id"], a["id"]])
        self.assertEqual(tag_id, second)
        self.assertEqual([], client.writes)

    def test_changed_pool_with_extra_member_gets_new_pool(self):
        a, b, outsider = [make_worker(value) for value in ("A", "B", "C")]
        client = FakeManager([a, b, outsider])
        original, _ = client.ensure_selection_tag([a["id"], b["id"]])
        client.records[outsider["id"]]["tags"] = [{"id": original}]
        replacement, _ = client.ensure_selection_tag([a["id"], b["id"]])
        self.assertNotEqual(original, replacement)
        self.assertEqual([{ "id": original}], client.records[outsider["id"]]["tags"])
        self.assertNotIn(replacement, {tag["id"] for tag in client.records[outsider["id"]]["tags"]})

    def test_unavailable_node_fails_before_tag_mutation(self):
        offline = make_worker("Offline", status="offline")
        client = FakeManager([offline])
        with self.assertRaises(adapter.IntegrationError):
            client.ensure_selection_tag([offline["id"]])
        self.assertEqual([], client.writes)

    def test_discovery_reads_full_details(self):
        a, b = make_worker("z"), make_worker("A")
        client = FakeManager([a, b])
        result = client.workers()
        self.assertEqual(["A", "z"], [worker["name"] for worker in result])
        self.assertIn("blender", result[0]["supported_task_types"])

    def test_malformed_manager_payloads_raise_actionable_errors(self):
        client = adapter.ManagerClient("http://manager:8080")
        for payload in (["unexpected"], {"settings": "invalid"}, {"settings": [None]}):
            with self.subTest(payload=payload), patch.object(client, "get", return_value=payload):
                with self.assertRaisesRegex(adapter.IntegrationError, "component description"):
                    client.require_job_type()
        with patch.object(client, "get", return_value={"workers": [None]}):
            with self.assertRaisesRegex(adapter.IntegrationError, "worker list"):
                client.workers()
        for payload in ([], {"id": "different-worker"}):
            with self.subTest(payload=payload), patch.object(client, "get", return_value=payload):
                with self.assertRaisesRegex(adapter.IntegrationError, "Worker details"):
                    client.worker("expected-worker")

    def test_runtime_deployment_is_idempotent_and_repairs_without_mutating_old_jobs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            addon, output = root / "addon", root / "output"
            runtime = addon / "runtime"
            runtime.mkdir(parents=True)
            (runtime / "worker.py").write_text("print('worker')\n")
            (runtime / "core").mkdir()
            (runtime / "core" / "learning.py").write_text("VERSION = 1\n")
            first = adapter.deploy_runtime(output, addon)
            self.assertEqual(first, adapter.deploy_runtime(output, addon))
            self.assertTrue((first.parent / "core" / "learning.py").is_file())
            first.write_text("changed\n")
            repaired = adapter.deploy_runtime(output, addon)
            self.assertNotEqual(first, repaired)
            self.assertEqual("print('worker')\n", repaired.read_text())
            self.assertEqual("changed\n", first.read_text())
            self.assertEqual(repaired, adapter.deploy_runtime(output, addon))

    def test_runtime_race_requires_matching_bytes_not_just_matching_marker(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            addon, output = root / "addon", root / "output"
            runtime = addon / "runtime"
            runtime.mkdir(parents=True)
            (runtime / "worker.py").write_bytes(b"correct runtime")
            def rival_install(staging, target):
                target.mkdir()
                (target / "package.sha256").write_bytes((staging / "package.sha256").read_bytes())
                (target / "worker.py").write_bytes(b"incomplete rival write")
                raise FileExistsError("another submitter created the destination")
            with patch.object(Path, "rename", rival_install):
                with self.assertRaisesRegex(adapter.IntegrationError, "publish the verified render runtime"):
                    adapter.deploy_runtime(output, addon)
            self.assertEqual([], list((output / ".node-render" / "runtime").glob("*.install-*")))
            repaired = adapter.deploy_runtime(output, addon)
            self.assertEqual(b"correct runtime", repaired.read_bytes())

    def test_runtime_copy_corruption_is_not_published(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            addon, output = root / "addon", root / "output"
            runtime = addon / "runtime"
            runtime.mkdir(parents=True)
            (runtime / "worker.py").write_bytes(b"correct runtime")
            read_bytes = Path.read_bytes
            def corrupt_read(path):
                if ".install-" in str(path) and path.name == "worker.py":
                    return b"truncated"
                return read_bytes(path)
            with patch.object(Path, "read_bytes", corrupt_read):
                with self.assertRaisesRegex(adapter.IntegrationError, "changed a file while writing"):
                    adapter.deploy_runtime(output, addon)
            self.assertEqual([], list((output / ".node-render" / "runtime").iterdir()))

    def test_manager_short_write_preserves_existing_script(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager, addon = root / "manager", root / "addon"
            scripts, resources = manager / "scripts", addon / "resources"
            scripts.mkdir(parents=True)
            resources.mkdir(parents=True)
            (manager / "flamenco-manager.exe").write_bytes(b"fixture")
            (resources / "node_render.js").write_bytes(b"complete new compiler")
            (scripts / "node_render.js").write_bytes(b"working previous compiler")
            read_bytes = Path.read_bytes
            def corrupt_read(path):
                if path.name.startswith(".node_render.js."):
                    return b"truncated"
                return read_bytes(path)
            with patch.object(Path, "read_bytes", corrupt_read):
                with self.assertRaisesRegex(adapter.IntegrationError, "changed a file while writing"):
                    adapter.install_manager_script(scripts, addon)
            self.assertEqual(b"working previous compiler", (scripts / "node_render.js").read_bytes())
            self.assertEqual([], list(scripts.glob(".node_render.js.*")))

    def test_installer_backs_up_previous_script_and_keeps_other_jobs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager, addon = root / "manager", root / "addon"
            scripts, resources = manager / "scripts", addon / "resources"
            scripts.mkdir(parents=True)
            resources.mkdir(parents=True)
            (manager / "flamenco-manager.exe").write_bytes(b"fixture")
            (resources / "node_render.js").write_text("const newVersion = 1;\n")
            (scripts / "node_render.js").write_text("old\n")
            (scripts / "other.js").write_text("keep\n")
            target = adapter.install_manager_script(scripts, addon)
            self.assertEqual("const newVersion = 1;\n", target.read_text())
            self.assertEqual("keep\n", (scripts / "other.js").read_text())
            self.assertEqual(1, len(list(scripts.glob("*.bak"))))
            self.assertEqual("old\n", next(scripts.glob("*.bak")).read_text())

    def test_manager_url_validation(self):
        self.assertEqual("http://localhost:8080", adapter.normalize_url("http://localhost:8080/"))
        for url in ("file:///tmp/test", "http://user:password@example.com", "example.com", "http://example.com/?x=1", "http://localhost:not-a-port"):
            with self.subTest(url=url), self.assertRaises(adapter.IntegrationError):
                adapter.normalize_url(url)

    def test_shared_paths_preserve_windows_mappings_unc_and_spaces(self):
        self.assertEqual(r"Z:\Shared Work\Results", adapter.normalize_shared_path(r"Z:\Shared Work\Results", "Windows"))
        self.assertEqual(r"\\NAS\render share\Results", adapter.normalize_shared_path(r"\\NAS\render share\Results", "Windows"))
        self.assertEqual(r"\\NAS\render share\Results", adapter.normalize_shared_path("//NAS/render share/Results", "Windows"))
        self.assertEqual(r"Z:\Farm\NodeRender", adapter.suggested_output_root("Z:/Farm/", "Windows"))
        self.assertEqual("/mnt/shared/NodeRender", adapter.suggested_output_root("/mnt/shared", "Linux"))
        for value in ("", "relative/path", "//renders/node-render", "~/Downloads"):
            with self.subTest(value=value), self.assertRaises(adapter.IntegrationError):
                adapter.normalize_shared_path(value, "Linux")
        for value in ("Z:relative", "\\rooted-without-drive", "../Results", "Z:\ninvalid"):
            with self.subTest(value=value), self.assertRaises(adapter.IntegrationError):
                adapter.normalize_shared_path(value, "Windows")

    def test_multiple_computers_require_reachable_manager_url(self):
        adapter.validate_worker_url("http://localhost:8080", 1)
        adapter.validate_worker_url("http://render-manager:8080", 2)
        for host in ("localhost", "127.0.0.1", "[::1]", "0.0.0.0", "[::ffff:127.0.0.1]"):
            with self.subTest(host=host), self.assertRaises(adapter.IntegrationError):
                adapter.validate_worker_url("http://" + host + ":8080", 2)

    def test_manager_component_version_and_missing_component_messages(self):
        client = adapter.ManagerClient("http://manager:8080")
        with patch.object(client, "get", return_value={"name": "node-render", "settings": [{"key": "runtime_version", "default": "0.4.4"}]}):
            self.assertEqual("node-render", client.require_job_type()["name"])
        with patch.object(client, "get", return_value={"name": "node-render", "settings": [{"key": "runtime_version", "default": "0.4.1"}]}):
            with self.assertRaisesRegex(adapter.IntegrationError, "Update Manager Component"):
                client.require_job_type()
        with patch.object(client, "get", return_value={"name": "node-render", "settings": []}):
            with self.assertRaisesRegex(adapter.IntegrationError, "Update Manager Component"):
                client.require_job_type()
        with patch.object(client, "get", side_effect=adapter.IntegrationError("Manager returned HTTP 404")):
            with self.assertRaisesRegex(adapter.IntegrationError, "Install Manager Component"):
                client.require_job_type()

    def test_discovery_uses_manager_platform_specific_storage(self):
        client = FakeManager([make_worker("A")])
        old = client.get
        def get(path):
            if path == "/api/v3/version":
                return {"version": "3.9.2"}
            if path == "/api/v3/configuration/shared-storage/users/windows":
                return {"location": "Z:/Farm", "shamanEnabled": False}
            return old(path)
        with patch.object(client, "get", side_effect=get), patch.object(adapter.platform, "system", return_value="Windows"):
            self.assertEqual("Z:/Farm", client.discover()["storage"]["location"])

    def test_local_output_probe_does_not_leave_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "shared output"
            adapter.check_local_output(root)
            self.assertEqual([], list((root / ".node-render" / "checks").iterdir()))
            file = Path(directory) / "file"
            file.write_text("cannot be a directory")
            with self.assertRaisesRegex(adapter.IntegrationError, "cannot read and write"):
                adapter.check_local_output(file)

    def test_submission_identity_is_readable_safe_and_unique(self):
        stamp = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)
        first = adapter.submission_identity("../日落: pavilion", stamp)
        second = adapter.submission_identity("../日落: pavilion", stamp)
        self.assertEqual("20261205T060000Z", first["submitted_at"])
        self.assertNotIn("/", first["output_label"])
        self.assertNotIn(":", first["output_label"])
        self.assertNotEqual(first["submission_token"], second["submission_token"])
        uuid.UUID(first["submission_token"])
        self.assertEqual("Render-CON.txt", adapter.safe_output_label("CON.txt"))
        self.assertEqual("Render", adapter.safe_output_label(" . "))

    def test_native_exit_requires_matching_terminal_job(self):
        job_id, token = str(uuid.uuid4()), str(uuid.uuid4())
        payload = {"id": job_id, "status": "failed", "activity": "Worker process exited",
                   "settings": {"submission_token": token}}
        client = adapter.ManagerClient("http://localhost:8080")
        with patch.object(client, "get", return_value=payload):
            self.assertIn("Worker process exited", client.job_failure(job_id, token))
            self.assertIsNone(client.job_failure(job_id, str(uuid.uuid4())))
            self.assertIsNone(client.job_failure(str(uuid.uuid4()), token))
            payload["status"] = "active"
            self.assertIsNone(client.job_failure(job_id, token))
            payload["status"] = "completed"
            self.assertIsNone(client.job_failure(job_id, token))

    def test_portable_receipt_ignores_worker_absolute_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            token = str(uuid.uuid4())
            folder = root / ".node-render" / "submissions"
            folder.mkdir(parents=True)
            file = folder / (token + ".json")
            receipt = {"submission_token": token, "relative_job_root": "Pavilion/20261205T060000Z-abcd-1234",
                       "job_root": "Q:/Worker-only-drive/Pavilion", "output_relative": "frames",
                       "report_relative": "report.html", "status": "completed", "job_id": str(uuid.uuid4())}
            file.write_text(json.dumps(receipt))
            result = adapter.read_submission(root, token)
            self.assertEqual(root / receipt["relative_job_root"] / "frames", result["output"])
            self.assertEqual(root / receipt["relative_job_root"] / "report.html", result["report"])
            for invalid in ("../outside", "/absolute", "Z:/absolute", "\\\\NAS\\share", ""):
                file.write_text(json.dumps(dict(receipt, relative_job_root=invalid)))
                with self.subTest(invalid=invalid), self.assertRaises(adapter.IntegrationError):
                    adapter.read_submission(root, token)


if __name__ == "__main__":
    unittest.main()
