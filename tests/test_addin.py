"""The Fusion side against a stand-in for Fusion's API. It can't show how Fusion itself behaves."""

import importlib
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class Handler:
    pass


adsk = mock.MagicMock()
for name in ("InputChanged", "Command", "CommandCreated", "WebRequest", "Custom"):
    setattr(adsk.core, f"{name}EventHandler", Handler)
with mock.patch.dict(sys.modules, {"adsk": adsk, "adsk.core": adsk.core, "adsk.fusion": adsk.fusion}):
    addin = importlib.import_module("ThingportFusion.ThingportFusion")


class Items(list):
    count = property(len)

    def add(self, name, selected):
        self.append(mock.Mock(title=name, isSelected=selected))

    def item(self, index):
        return self[index]


class PickerTest(unittest.TestCase):
    def setUp(self):
        self.command = mock.MagicMock()
        self.items = Items()
        self.command.commandInputs.addRadioButtonGroupCommandInput.return_value.listItems = self.items
        self.search = self.command.commandInputs.addStringValueInput.return_value

    def picker(self, suggested=None):
        return addin._ModelPicker(self.command, [("a", "Box", ""), ("b", "Halter", ""), ("c", "Box", "")], suggested)

    def type(self, picker, text):
        self.search.value = text
        changed = mock.Mock()
        changed.input.id = "search"
        picker.notify(changed)

    def test_new_model_unless_one_is_suggested(self):
        self.assertIsNone(self.picker().model()[0])
        self.items.clear()
        self.assertEqual(self.picker(("b", "Halter")).model()[0], "b")
        self.assertEqual([i.title for i in self.items], ["Create a new model", "Halter", "Box", "Box"])

    def test_typing_selects_the_first_match_and_same_titles_stay_apart(self):
        picker = self.picker()
        self.type(picker, "hal")
        self.assertEqual(picker.model()[0], "b")
        self.type(picker, "box")
        self.items[1].isSelected, self.items[2].isSelected = False, True
        self.assertEqual(picker.model()[0], "c")
        self.type(picker, "nothing like it")
        self.assertIsNone(picker.model()[0])

    def test_another_command_does_not_send(self):
        self.picker()
        self.assertIs(self.command.isExecutedWhenPreEmpted, False)


class OpenTest(unittest.TestCase):
    def opening(self, item_id, file, private="cmy1"):
        app = mock.MagicMock()
        app.data.findFileById.return_value = file
        args = mock.Mock(privateInfo=private, isCanceled=False)
        with (
            mock.patch.object(addin, "_app", return_value=app),
            mock.patch.object(addin, "_load_settings", return_value=("https://t", "tp_x")),
            mock.patch.object(addin.thingport, "linked_item_id", side_effect=item_id),
        ):
            addin._OpeningFromLink().notify(args)
        return args.isCanceled, app.fireCustomEvent.called

    def test_original_replaces_the_copy_only_when_it_can_be_opened(self):
        self.assertEqual(self.opening(["urn:x"], object()), (True, True))
        self.assertEqual(self.opening(["urn:x"], None), (False, False))
        self.assertEqual(self.opening([None], object()), (False, False))
        self.assertEqual(self.opening(addin.thingport.ThingportError("offline"), object()), (False, False))
        self.assertEqual(self.opening(["urn:x"], object(), private="../x"), (False, False))


class Choice:
    def __init__(self):
        self.listItems = Items()

    @property
    def selectedItem(self):
        return next(mock.Mock(index=i) for i, item in enumerate(self.listItems) if item.isSelected)


def collection(*items):
    return mock.Mock(count=len(items), item=lambda i: items[i])


class SyncTest(unittest.TestCase):
    def file(self, name, ext="f3d"):
        file = mock.Mock(id=name, versionNumber=2, fileExtension=ext)
        file.name = name
        return file

    def review(self, *targets, models=(), names="0123456789"):
        command = mock.MagicMock()
        self.choices = [Choice() for _ in targets]
        command.commandInputs.addDropDownCommandInput.side_effect = self.choices
        return addin._SyncReview(command, [("P", self.file(names[i]), t) for i, t in enumerate(targets)], 0, models)

    def test_defaults_and_shared_suggestions(self):
        review = self.review(("update", "a", "A"), ("suggested", "b", "B"), ("new", None, ""),
                             ("suggested", "c", "C"), ("suggested", "c", "C"), names="01233")
        self.assertEqual([(f.name, m, link) for f, m, link in review.jobs()],
                         [("0", "a", False), ("1", "b", True), ("2", None, False)])

    def test_differently_named_designs_share_a_model(self):
        review = self.review(("suggested", "c", "C"), ("suggested", "c", "C"))
        self.assertEqual([m for _, m, _ in review.jobs()], ["c", "c"])

    def test_new_designs_can_be_left_out_at_once(self):
        review = self.review(("update", "a", "A"), ("new", None, ""))
        items = self.choices[1].listItems
        items[1].isSelected = False  # Fusion deselects the others by itself
        changed = mock.Mock()
        changed.input.id, changed.input.value = "new", False
        review.notify(changed)
        self.assertEqual([m for _, m, _ in review.jobs()], ["a"])

    def search(self, review, number, text):
        changed = mock.Mock()
        changed.input.id, changed.input.value = f"search{number}", text
        review.notify(changed)

    def test_a_model_can_be_searched_for_one_design(self):
        review = self.review(("new", None, ""), ("new", None, ""), models=[("m1", "Backofen Knauf", "nob"), ("m2", "Box")])
        self.search(review, 1, "backofen")
        self.assertEqual([(m, link) for _, m, link in review.jobs()], [(None, False), ("m1", True)])
        self.search(review, 1, "nothing like it")
        self.assertEqual(len(review.jobs()), 1)
        self.search(review, 1, "")
        self.assertEqual([m for _, m, _ in review.jobs()], [None, None])

    def test_clearing_a_search_does_not_bring_back_a_left_out_design(self):
        review = self.review(("new", None, ""), models=[("m1", "Box")])
        changed = mock.Mock()
        changed.input.id, changed.input.value = "new", False
        review.notify(changed)
        for text in ("box", ""):
            self.search(review, 0, text)
        self.assertEqual(review.jobs(), [])

    def test_punctuation_alone_finds_nothing(self):
        review = self.review(("new", None, ""), models=[("m1", "Newest")])
        for text in "-_(.":
            self.search(review, 0, text)
            self.assertEqual(review.jobs(), [])

    def test_similar_models_need_a_choice(self):
        review = self.review(("new", None, ""), models=[])
        self.assertEqual(len(review.jobs()), 1)
        with mock.patch.object(addin.thingport, "similar_models", return_value=[("m1", "Knauf")]):
            review = self.review(("new", None, ""))
        self.assertEqual(review.jobs(), [])
        self.assertEqual([i.title for i in self.choices[0].listItems], ["Skip", "Create a new model", "Add to: Knauf"])

    def test_designs_in_subfolders_are_found_and_drawings_are_not(self):
        sub = mock.Mock(dataFiles=collection(self.file("b")), dataFolders=collection())
        root = mock.Mock(dataFiles=collection(self.file("a"), self.file("d", "f2d")), dataFolders=collection(sub))
        self.assertEqual([f.name for f in addin._designs_in(root, lambda: False)], ["a", "b"])

    def run_sync(self, files, open_documents=(), upload=None):
        app = mock.MagicMock()
        app.documents.count, app.documents.item = len(open_documents), lambda i: open_documents[i]
        app.userInterface.createProgressDialog.return_value.wasCancelled = False
        addin._sync_jobs[:] = [(f, None, False) for f in files]
        with (
            mock.patch.object(addin, "_app", return_value=app),
            mock.patch.object(addin, "_connect", return_value=(None, "")),
            mock.patch.object(addin, "_upload", side_effect=upload or (lambda *a: ("id", ""))),
        ):
            addin._sync()
        return app, app.userInterface.messageBox.call_args[0][0]

    def test_one_failure_does_not_stop_the_rest_and_documents_are_closed(self):
        results = [RuntimeError("x"), ("id", "")]
        app, text = self.run_sync([self.file("a"), self.file("b")], upload=results)
        self.assertIn("1 of 2 designs sent", text)
        self.assertIn("a: Fusion could not", text)
        self.assertEqual(app.documents.open.return_value.close.call_args_list, [mock.call(False)] * 2)

    def test_documents_the_user_has_open_stay_open_and_unsaved_ones_are_left_alone(self):
        saved, changed = mock.MagicMock(isModified=False), mock.MagicMock(isModified=True)
        saved.dataFile.id, changed.dataFile.id = "a", "b"
        saved.dataFile.versionNumber = 2
        _, text = self.run_sync([self.file("a"), self.file("b")], [saved, changed])
        self.assertIn("b: has unsaved changes", text)
        saved.close.assert_not_called()
        changed.close.assert_not_called()


    def test_another_open_version_is_not_sent_as_the_new_one(self):
        old = mock.MagicMock(isModified=False)
        old.dataFile.id, old.dataFile.versionNumber = "a", 1
        _, text = self.run_sync([self.file("a")], [old])
        self.assertIn("0 of 1", text)

    def compare(self, projects, target):
        app = mock.MagicMock()
        app.data.dataProjects = collection(*projects)
        app.userInterface.createProgressDialog.return_value.wasCancelled = False
        with (
            mock.patch.object(addin, "_app", return_value=app),
            mock.patch.object(addin, "_connect", return_value=(None, "")),
            mock.patch.object(addin.thingport, "all_models", return_value=[]),
            mock.patch.object(addin.thingport, "sync_target", side_effect=target) as asked,
            mock.patch.object(addin, "_SyncReview") as review,
        ):
            try:
                addin._start_sync(mock.MagicMock())
            except addin.thingport.ThingportError as err:
                return asked.call_count, str(err)
        return asked.call_count, [row[1].name for row in review.call_args[0][1]] if review.called else None

    def project(self, *names):
        return mock.Mock(rootFolder=mock.Mock(dataFiles=collection(*map(self.file, names)), dataFolders=collection()))

    def test_a_broken_project_or_design_does_not_stop_the_comparison(self):
        broken = mock.Mock(rootFolder=None)
        new = ("new", None, "")
        self.assertEqual(self.compare([broken, self.project("a", "b")], [TypeError("x"), new]), (2, ["b"]))

    def test_offline_stops_early(self):
        calls, text = self.compare([self.project(*"abcdefgh")], addin.thingport.ThingportError("offline"))
        self.assertEqual(calls, 3)
        self.assertIn("offline", text)


class StartTest(unittest.TestCase):
    def test_failed_start_sends_nothing(self):
        args = mock.MagicMock()
        with mock.patch.object(addin, "_app"), mock.patch.object(addin, "_load_settings", return_value=("", "")):
            addin._Created(addin._start_send).notify(args)
        args.command.execute.add.assert_not_called()

    def test_run_and_stop(self):
        with mock.patch.object(addin, "_app"):
            addin.run(None)
            addin.stop(None)
        self.assertEqual(addin._handlers, [])


if __name__ == "__main__":
    unittest.main()
