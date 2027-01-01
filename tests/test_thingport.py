import base64
import io
import json
import os
import re
import sys
import time
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "ThingportFusion"))
from lib import thingport as tp

ITEM = "urn:adsk.wipprod:dm.lineage:hC6k4hndRWaeIVhIjvHu8w"
WEB = "https://example.autodesk360.com/g/data/x"
FILES = {"3mf": b"m", "step": b"s", "f3d": b"f"}


def _matches(query, text):
    """Thingport's search: punctuation inside a query word is dropped, then words match by their start."""
    words = re.findall(r"\w+", text.casefold())
    terms = [re.sub(r"[\W_]", "", t) for t in query.casefold().split()]
    return bool(terms) and all(any(w.startswith(t) for w in words) for t in terms)


class FakeThingport:
    """Answers like Thingport's MCP endpoint, for the tools the add-in uses."""

    def __init__(self):
        self.models, self.next_id, self.fail_on, self.sent = {}, 0, None, {}

    def new_id(self):
        self.next_id += 1
        return f"id{self.next_id}"

    def post(self, url, headers, body):
        assert url == "https://t.example/api/mcp" and headers["Authorization"] == "Bearer tp_x"
        params = json.loads(body)["params"]
        if self.fail_on == params["name"]:
            result = {"isError": True, "content": [{"type": "text", "text": "turned off"}]}
        else:
            data = getattr(self, params["name"])(**params["arguments"])
            result = {"content": [{"type": "text", "text": json.dumps(data)}]}
        return 200, json.dumps({"jsonrpc": "2.0", "id": 1, "result": result})

    def add(self, description="", names=(), title=""):
        model_id = self.new_id()
        files = [{"id": self.new_id(), "name": n, "kind": "plate"} for n in names]
        self.models[model_id] = {"title": title, "description": description, "files": files}
        return model_id

    def search_models(self, query, limit):
        return {
            "models": [
                {"id": i, "title": m["title"], "primary_file": m["files"][0] if m["files"] else None}
                for i, m in self.models.items()
                if _matches(query, m["title"] + " " + m["description"])
            ]
        }

    def list_models(self, limit, offset):
        found = [
            {"id": i, "title": m["title"], "primary_file": m["files"][0] if m["files"] else None}
            for i, m in self.models.items()
        ]
        return {"models": found[offset : offset + limit]}

    def get_model(self, id):
        model = self.models[id]
        files = {
            key: [{"name": f["name"]} for f in model["files"] if (f["kind"] == "plate") == (key == "files")]
            for key in ("files", "supporting_files")
        }
        return {"id": id, "title": model["title"], "description": model["description"] or None, **files}

    def edit_model(self, model_id, description):
        self.models[model_id]["description"] = description
        return {}

    def upload_model(self, title, description, files):
        return {"model": {"id": self.add(description, [f["name"] for f in files], title)}}

    def list_model_files(self, model_id):
        return {"files": self.models[model_id]["files"]}

    def add_model_files(self, model_id, files):
        for f in files:
            self.models[model_id]["files"].append({"id": self.new_id(), "name": f["name"], "kind": f["kind"]})
            self.sent[f["name"]] = base64.b64decode(f["base64"])
        return {"results": [{"name": f["name"]} for f in files]}

    def set_model_file_role(self, model_id, file_id, role):
        next(f for f in self.models[model_id]["files"] if f["id"] == file_id)["kind"] = role
        return {}

    def kinds(self, model_id):
        return {f["name"]: f["kind"] for f in self.models[model_id]["files"]}


class SendTest(unittest.TestCase):
    def setUp(self):
        self.server = FakeThingport()
        self.client = tp.Client("https://t.example/", "tp_x", self.server.post)

    def send(self, version, model_id=None, name="Halter"):
        model_id = model_id or (tp.find_model(self.client, ITEM) or [None])[0]
        return tp.send(self.client, model_id, ITEM, WEB, name, version, FILES)

    def test_first_send_creates_then_new_version_updates_same_model(self):
        first = self.send(7)
        self.assertEqual(
            self.server.kinds(first),
            {"Halter v7 fusion.3mf": "plate", "Halter v7 fusion.step": "supporting", "Halter v7 fusion.f3d": "supporting"},
        )
        self.assertEqual(self.send(8), first)
        kinds = self.server.kinds(first)
        self.assertEqual((kinds["Halter v7 fusion.3mf"], kinds["Halter v8 fusion.3mf"]), ("supporting", "plate"))
        self.assertEqual(len(kinds), 6)

    def test_sending_again_adds_nothing(self):
        model = self.send(7)
        before = list(self.server.models[model]["files"])
        self.send(7)
        self.assertEqual(self.server.models[model]["files"], before)
        self.assertEqual(len(self.server.models), 1)

    def test_retry_after_failure_completes_the_same_model(self):
        self.server.fail_on = "add_model_files"
        with self.assertRaises(tp.ThingportError):
            self.send(7)
        self.server.fail_on = None
        self.assertEqual(len(self.server.kinds(self.send(7))), 3)
        self.assertEqual(len(self.server.models), 1)

    def test_slicer_project_and_other_files_stay_plates(self):
        model = self.server.add("Mine", ["Halter.3mf", "Halter v7.3mf", "Halter v8.3mf", "Halter v99.3mf"])
        tp.send(self.client, model, ITEM, WEB, "Halter", 8, FILES, link=True)
        self.assertEqual(tp.find_model(self.client, ITEM), (model, ""))
        kinds = self.server.kinds(model)
        for name in ("Halter.3mf", "Halter v7.3mf", "Halter v8.3mf", "Halter v99.3mf", "Halter v8 fusion.3mf"):
            self.assertEqual(kinds[name], "plate")
        self.assertTrue(self.server.models[model]["description"].startswith("Mine"))

    def test_older_version_is_refused(self):
        model = self.send(8)
        with self.assertRaisesRegex(tp.ThingportError, "newer"):
            self.send(7)
        self.assertEqual(self.server.kinds(model)["Halter v8 fusion.3mf"], "plate")

    def test_refused_send_does_not_link_the_model(self):
        model = self.server.add("Mine", ["Halter v9 fusion.3mf"])
        with self.assertRaisesRegex(tp.ThingportError, "newer"):
            tp.send(self.client, model, ITEM, WEB, "Halter", 1, FILES, link=True)
        self.assertEqual(self.server.models[model]["description"], "Mine")

    def test_rename_neither_duplicates_nor_keeps_old_plates(self):
        model = self.send(7, name="halter")
        self.send(7, name="Halter")
        self.assertEqual(len(self.server.kinds(model)), 3)
        self.send(8, name="Griff")
        plates = [n for n, kind in self.server.kinds(model).items() if kind == "plate"]
        self.assertEqual(plates, ["Griff v8 fusion.3mf"])

    def test_long_names_keep_their_version(self):
        for name in ("x" * 300, "测" * 300):
            sent = f"{tp.file_base(name)} v999999 fusion.step"
            self.assertLessEqual(len(sent.encode()), 240)
            self.assertTrue(tp.OWN_FILE.fullmatch(sent))

    def test_one_model_can_hold_several_designs(self):
        model = self.server.add("Mine", title="Photobox")
        for version, item, name in [(5, ITEM, "LED"), (2, "urn:other", "Monitor"), (6, ITEM, "LED"), (3, "urn:other", "Monitor")]:
            tp.send(self.client, model, item, WEB, name, version, FILES, link=True)
        plates = sorted(n for n, kind in self.server.kinds(model).items() if kind == "plate")
        self.assertEqual(plates, ["LED v6 fusion.3mf", "Monitor v3 fusion.3mf"])
        self.assertEqual(self.server.models[model]["description"].count(tp.LINK_LINE), 2)
        for item, name, version in [(ITEM, "LED", 6), ("urn:other", "Monitor", 3)]:
            self.assertEqual(tp.sync_target(self.client, [], item, name, version)[0], "current")
        self.assertIsNone(tp.linked_item_id(self.client, model))

    def test_two_designs_of_one_name_in_a_model_are_refused(self):
        model = self.send(1)
        before = self.server.models[model]["description"]
        with self.assertRaisesRegex(tp.ThingportError, "another Fusion design"):
            tp.send(self.client, model, "urn:other", WEB, "Halter", 1, FILES, link=True)
        self.assertEqual(self.server.models[model]["description"], before)

    def shared_model(self):
        model = self.server.add("Mine", title="Box")
        for item, name, version in [(ITEM, "Lid", 3), ("urn:other", "Base", 2)]:
            tp.send(self.client, model, item, WEB, name, version, FILES, link=True)
        return model

    def test_renaming_to_a_siblings_name_is_refused(self):
        model = self.shared_model()
        before = self.server.kinds(model)
        for version in (2, 3, 4):
            with self.assertRaisesRegex(tp.ThingportError, "another Fusion design"):
                tp.send(self.client, model, "urn:other", WEB, "Lid", version, FILES)
            with self.assertRaisesRegex(tp.ThingportError, "another Fusion design"):
                tp.sync_target(self.client, [], "urn:other", "Lid", version)
        self.assertEqual(self.server.kinds(model), before)

    def test_a_siblings_former_name_stays_taken(self):
        model = self.shared_model()
        for version in (4, 5):  # a rename must not lock the design out of its own files
            tp.send(self.client, model, ITEM, WEB, "Cover", version, FILES)
        self.assertEqual(tp.sync_target(self.client, [], ITEM, "Cover", 5)[0], "current")
        for name in ("Lid", "Cover"):
            with self.assertRaisesRegex(tp.ThingportError, "another Fusion design"):
                tp.send(self.client, model, "urn:other", WEB, name, 9, FILES)

    def test_a_broken_first_send_keeps_the_name_taken(self):
        model = self.server.add("Mine", title="Box")
        self.server.fail_on = "add_model_files"
        with self.assertRaisesRegex(tp.ThingportError, "turned off"):
            tp.send(self.client, model, ITEM, WEB, "Lid", 1, FILES, link=True)
        self.server.fail_on = None
        with self.assertRaisesRegex(tp.ThingportError, "another Fusion design"):
            tp.send(self.client, model, "urn:other", WEB, "Lid", 1, FILES, link=True)
        tp.send(self.client, model, ITEM, WEB, "Lid", 1, FILES)
        self.assertEqual(len(self.server.kinds(model)), 3)

    def test_a_model_that_would_be_refused_is_not_suggested(self):
        self.send(1, name="Lid")
        models = [tp.with_file_names(self.client, m) for m in tp.all_models(self.client)]
        self.assertEqual(tp.sync_target(self.client, models, "urn:other", "Lid", 1)[0], "new")

    def test_too_large_file_sends_nothing(self):
        with self.assertRaisesRegex(tp.ThingportError, "24 MB"):
            tp.send(self.client, None, ITEM, WEB, "X", 1, {"3mf": bytes(tp.MAX_FILE_BYTES + 1)})
        self.assertEqual(self.server.models, {})

    def test_too_large_step_goes_as_zip_and_counts_as_sent(self):
        step = b"#1=POINT;" * (tp.MAX_FILE_BYTES // 9 + 1)
        model = self.send(1)  # an older version, so that the update path is covered too
        for _ in range(2):  # sending again adds nothing
            tp.send(self.client, model, ITEM, WEB, "Halter", 2, {**FILES, "step": step})
        kinds = self.server.kinds(model)
        self.assertEqual(kinds["Halter v2 fusion.step.zip"], "supporting")
        self.assertNotIn("Halter v2 fusion.step", kinds)
        self.assertEqual(len(self.server.models[model]["files"]), 6)
        with zipfile.ZipFile(io.BytesIO(self.server.sent["Halter v2 fusion.step.zip"])) as archive:
            self.assertEqual(archive.read("Halter v2 fusion.step"), step)
        self.assertEqual(tp.sync_target(self.client, [], ITEM, "Halter", 2)[0], "current")
        tp.send(self.client, model, "urn:other", WEB, "LED", 1, FILES, link=True)
        self.assertEqual(tp.sync_target(self.client, [], ITEM, "Halter", 2)[0], "current")

    def test_step_too_large_even_as_zip_sends_nothing(self):
        with self.assertRaisesRegex(tp.ThingportError, "STEP.*24 MB"):
            tp.send(self.client, None, ITEM, WEB, "X", 1, {**FILES, "step": os.urandom(tp.MAX_FILE_BYTES + 1)})
        self.assertEqual(self.server.models, {})

    def test_decomposed_umlauts_and_path_characters(self):
        model = self.send(1, name="../Tu\u0308r/Griff")
        self.assertIn("_Tür_Griff v1 fusion.3mf", self.server.kinds(model))


class SuggestTest(unittest.TestCase):
    setUp = SendTest.setUp

    def suggest(self, name, opened_from=""):
        return tp.suggest_model(self.client, tp.all_models(self.client), name, opened_from)

    def test_same_title_is_suggested_but_similar_is_not(self):
        model = self.server.add(title="Skadis PC-Rack")
        self.server.add(title="Skadis PC-Rack 2")
        self.assertEqual(self.suggest("skadis pc-rack"), (model, "Skadis PC-Rack"))
        self.assertIsNone(self.suggest("Skadis"))

    def test_names_with_punctuation_are_found(self):
        for name in ("Halter_v2", "Rev 1.5 mount", "Wall/Hook", "Bob's Clip", "USB-C Holder"):
            model = self.server.add(title=name)
            self.assertEqual(self.suggest(name), (model, name))

    def test_found_among_many_similar_and_with_decomposed_umlauts(self):
        for n in range(60):
            self.server.add(title=f"Adapter Wall {n}")
        model = self.server.add(title="Wall T\u00fcrgriff")
        self.assertEqual(self.suggest("Wall Tu\u0308rgriff"), (model, "Wall T\u00fcrgriff"))

    def test_file_name_counts_too(self):
        model = self.server.add(names=["Halter.3mf"], title="Something")
        self.assertEqual(self.suggest("Halter"), (model, "Something"))

    def test_two_same_titles_are_left_to_the_user(self):
        self.server.add(title="Box")
        self.server.add(title="Box")
        self.assertIsNone(self.suggest("Box"))

    def test_model_it_was_opened_from_wins_unless_linked_or_gone(self):
        self.server.add(title="Box")
        source = self.server.add(title="Other")
        self.assertEqual(self.suggest("Box", source), (source, "Other"))
        tp.link_model(self.client, source, ITEM, WEB, "Halter")
        self.assertIsNone(self.suggest("Box", source))
        self.server.fail_on = "get_model"
        self.assertIsNone(self.suggest("Box", "gone"))


class InputTest(unittest.TestCase):
    def test_bad_answers_become_readable_errors(self):
        for status, text in [(401, "{}"), (502, "<html>"), (200, "[]"), (200, "[" * 200000), (403, '{"error":{"message":"off"}}')]:
            with self.assertRaises(tp.ThingportError):
                tp.Client("https://t", "tp_x", lambda *_, a=(status, text): a).call("get_model", id="x")

    def test_server_text_is_cut_and_never_shows_the_token(self):
        for answer in ({"error": {"message": "Bearer tp_secret " + "x" * 9999}},
                       {"result": {"isError": True, "content": [{"text": "Bearer tp_secret " + "x" * 9999}]}}):
            client = tp.Client("https://t.example", "tp_secret", lambda *_, a=answer: (200, json.dumps(a)))
            with self.assertRaises(tp.ThingportError) as caught:
                client.call("search_models")
            self.assertNotIn("tp_secret", str(caught.exception))
            self.assertLess(len(str(caught.exception)), 400)

    def test_an_endless_list_ends(self):
        client = mock.Mock()
        client.call = lambda tool, limit, offset: {
            "models": [{"id": f"m{offset + i}", "title": "x", "primary_file": None} for i in range(limit)]}
        with self.assertRaisesRegex(tp.ThingportError, "more models"):
            tp.all_models(client)

    def test_a_huge_description_is_not_searched_for_a_link(self):
        client = mock.Mock()
        client.call.return_value = {"description": "abcdefghijklmnopqrstuvwx " * 200_000 + tp.LINK_LINE}
        started = time.monotonic()
        self.assertIsNone(tp.linked_item_id(client, "m1"))
        self.assertLess(time.monotonic() - started, 1)

    def test_settings(self):
        self.assertEqual(tp.check_settings(" https://t.example/ ", " tp_a-B_1 "), ("https://t.example", "tp_a-B_1"))
        for url, token in [("http://t.example", "tp_a"), ('https://t"x', "tp_a"), ("https://t", 'tp_a" -x'), ("https://t", "tp_a\nb"),
                           ("https://t:\u0664\u0664\u0663", "tp_a"), ("https://t", "tp_" + "a" * 201)]:
            with self.assertRaises(tp.ThingportError):
                tp.check_settings(url, token)

    def test_web_url_cannot_add_markdown(self):
        self.assertNotIn("evil", tp._link_text(ITEM, "https://x/) ![p](https://evil/p.png)", "a](https://evil)"))
        self.assertIn(WEB, tp._link_text(ITEM, WEB, "Halter"))

    def test_search_while_typing(self):
        models = [("id1", "Skadis PC-Rack", ""), ("id2", "Rack Türgriff", ""), ("id3", "Box", "")]
        for text, ids in [("rack", ["id2", "id1"]), ("pc ska", ["id1"]), ("tu\u0308r", ["id2"]), ("xyz", []),
                          ("https://t.example/models/id3?x=1", ["id3"]), ("", ["id1", "id2", "id3"])]:
            self.assertEqual([m[0] for m in tp.matching_models(models, text)], ids, text)


class FileNameTest(unittest.TestCase):
    setUp = SendTest.setUp

    def models(self):
        return [tp.with_file_names(self.client, m) for m in tp.all_models(self.client)]

    def test_designs_are_found_by_any_file_name_even_in_a_linked_model(self):
        model = self.server.add(names=["a.3mf", "Photobox_LED v5.f3d", "Photobox_Monitor v12.step"], title="Photobox")
        tp.link_model(self.client, model, "urn:other", WEB, "Photobox_Monitor")
        self.assertEqual(tp.suggest_model(self.client, self.models(), "Photobox_LED"), (model, "Photobox"))

    def test_similar_names(self):
        knob = self.server.add(names=["CE3PRO_nob_test v3.3mf"], title="Backofen Ersatzknauf")
        self.server.add(title="Skadis Halter")
        models = self.models()
        self.assertEqual([m[0] for m in tp.similar_models(models, "nob test 2")], [knob])
        self.assertEqual(tp.similar_models(models, "Ganz was anderes Halter"), [])
        self.assertEqual(tp.similar_models(models, "1"), [])

    def test_search_covers_file_names(self):
        model = self.server.add(names=["ipcam_holder v2.f3d"], title="IP-Kamera Halter")
        self.assertEqual([m[0] for m in tp.matching_models(self.models(), "ipcam")], [model])


class LinkedDesignTest(unittest.TestCase):
    setUp = SendTest.setUp

    def test_where_a_design_belongs(self):
        def target(version):
            return tp.sync_target(self.client, tp.all_models(self.client), ITEM, "Halter", version)

        self.assertEqual(target(3), ("new", None, ""))
        model = self.server.add(title="Halter")
        self.assertEqual(target(3), ("suggested", model, "Halter"))
        tp.link_model(self.client, model, ITEM, WEB, "Halter")
        self.assertEqual(target(3)[0], "update")
        tp.send(self.client, model, ITEM, WEB, "Halter", 3, FILES)
        self.assertEqual((target(3)[0], target(4)[0]), ("current", "update"))
        with self.assertRaisesRegex(tp.ThingportError, "newer"):
            target(2)

    def test_a_send_that_broke_off_is_not_current(self):
        self.server.fail_on = "add_model_files"
        with self.assertRaises(tp.ThingportError):
            tp.send(self.client, None, ITEM, WEB, "Halter", 1, FILES)
        self.server.fail_on = None
        self.assertEqual(tp.sync_target(self.client, [], ITEM, "Halter", 1)[0], "update")

    def test_the_real_title_of_a_linked_model_is_returned(self):
        model = self.server.add(f"{tp.LINK_LINE} {tp.marker(ITEM)}", title="Copied from somebody")
        self.assertEqual(tp.sync_target(self.client, [], ITEM, "Halter", 1), ("update", model, "Copied from somebody"))

    def test_a_server_repeating_a_page_does_not_hang(self):
        self.server.list_models = lambda limit, offset: {
            "models": [{"id": str(i), "title": "x", "primary_file": None} for i in range(50)]
        }
        self.assertEqual(len(tp.all_models(self.client)), 50)

    def test_all_pages_are_listed(self):
        for n in range(100):
            self.server.add(title=str(n))
        self.assertEqual(len(tp.all_models(self.client)), 100)

    def test_design_is_found_in_the_link(self):
        part = base64.urlsafe_b64encode(ITEM.encode()).decode().rstrip("=")
        web = f"https://x.autodesk360.com/g/projects/1/data/dXJuOmFkc2sud2lwcHJvZDpmcy5mb2xkZXI/{part}"
        model = self.server.add("Mine")
        tp.link_model(self.client, model, ITEM, web, "Halter")
        self.assertEqual(tp.linked_item_id(self.client, model), ITEM)

    def test_link_to_another_design_is_not_followed(self):
        part = base64.urlsafe_b64encode(b"urn:adsk.wipprod:dm.lineage:other").decode()
        model = self.server.add(f"https://x/{part}\n\n{tp.LINK_LINE} {tp.marker(ITEM)}")
        self.assertIsNone(tp.linked_item_id(self.client, model))
        self.assertIsNone(tp.linked_item_id(self.client, self.server.add("Mine")))


if __name__ == "__main__":
    unittest.main()
