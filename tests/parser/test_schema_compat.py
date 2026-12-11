from enum import Enum, IntEnum
import unittest

from RePoE.parser.modules.mods import _is_essence_only as poe1_is_essence_only
from RePoE.parser.poe2.mods import _is_essence_only as poe2_is_essence_only
from RePoE.parser.poe2.skill_gems import _convert_gem_type, convert_gem


class GemTypes(IntEnum):
    ACTIVE = 0
    SUPPORT = 1
    META = 2


class PlainGemTypes(Enum):
    ACTIVE = 0
    SUPPORT = 1
    META = 2


class SchemaCompatTests(unittest.TestCase):
    def test_is_essence_only_supports_legacy_and_1_0_columns(self):
        for fn in (poe2_is_essence_only, poe1_is_essence_only):
            self.assertFalse(fn({"IsEssenceOnlyModifier": 0}))
            self.assertTrue(fn({"IsEssenceOnlyModifier": 1}))
            self.assertFalse(fn({"IsUnscalable": False}))
            self.assertTrue(fn({"IsUnscalable": True}))

    def test_convert_gem_type_supports_int_and_enum_values(self):
        self.assertEqual(_convert_gem_type(0), "active")
        self.assertEqual(_convert_gem_type(1), "support")
        self.assertEqual(_convert_gem_type(2), "spirit")
        self.assertEqual(_convert_gem_type(GemTypes.ACTIVE), "active")
        self.assertEqual(_convert_gem_type(GemTypes.SUPPORT), "support")
        self.assertEqual(_convert_gem_type(GemTypes.META), "spirit")
        self.assertEqual(_convert_gem_type(PlainGemTypes.ACTIVE), "active")
        self.assertEqual(_convert_gem_type(PlainGemTypes.SUPPORT), "support")
        self.assertEqual(_convert_gem_type(PlainGemTypes.META), "spirit")

        skill_gem = {
            "GemType": GemTypes.META,
            "GemColour": 3,
            "StrengthRequirementPercent": 0,
            "DexterityRequirementPercent": 0,
            "IntelligenceRequirementPercent": 100,
            "BaseItemType": None,
            "CraftingTypes": [],
            "CraftingLevel": 1,
            "TutorialVideo": None,
            "UI_Image": None,
        }
        gem_effect = {
            "GemTags": [],
            "GrantedEffect": {"Id": "MetaSkill", "ActiveSkill": {"Icon_DDSFile": None}},
            "AdditionalGrantedEffects": [],
            "SupportName": None,
            "SupportText": None,
            "Name": "Cast on Freeze",
        }
        converted = convert_gem(skill_gem, gem_effect, None)
        self.assertEqual(converted["gem_type"], "spirit")

    def test_convert_gem_type_accepts_names_and_rejects_invalid_values(self):
        self.assertEqual(_convert_gem_type("Active"), "active")
        self.assertEqual(_convert_gem_type("Support"), "support")
        self.assertEqual(_convert_gem_type("Meta"), "spirit")
        self.assertEqual(_convert_gem_type("Spirit"), "spirit")
        for bad in (-1, -2, 3, True, False, None, "unknown", ""):
            with self.subTest(raw=bad), self.assertRaises(ValueError):
                _convert_gem_type(bad)
