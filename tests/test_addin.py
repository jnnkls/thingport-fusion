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
        return addin._ModelPicker(self.command, [("a", "Box"), ("b", "Halter"), ("c", "Box")], suggested)

    def type(self, picker, text):
        self.search.value = text
        changed = mock.Mock()
        changed.input.id = "search"
        picker.notify(changed)

    def test_new_model_unless_one_is_suggested(self):
        self.assertIsNone(self.picker().model_id())
        self.items.clear()
        self.assertEqual(self.picker(("b", "Halter")).model_id(), "b")
        self.assertEqual([i.title for i in self.items], ["Create a new model", "Halter", "Box", "Box"])

    def test_typing_selects_the_first_match_and_same_titles_stay_apart(self):
        picker = self.picker()
        self.type(picker, "hal")
        self.assertEqual(picker.model_id(), "b")
        self.type(picker, "box")
        self.items[1].isSelected, self.items[2].isSelected = False, True
        self.assertEqual(picker.model_id(), "c")
        self.type(picker, "nothing like it")
        self.assertIsNone(picker.model_id())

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
