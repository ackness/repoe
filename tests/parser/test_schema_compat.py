from enum import Enum, IntEnum
import unittest
from unittest.mock import patch

from RePoE.parser.constants import COOLDOWN_BYPASS_TYPES
from RePoE.parser.modules.mods import _is_essence_only as poe1_is_essence_only
from RePoE.parser.poe2 import base_items
from RePoE.parser.poe2.skills import GemConverter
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
        self.assertFalse(poe1_is_essence_only({"IsUnscalable": False}))
        self.assertTrue(poe1_is_essence_only({"IsUnscalable": True}))
        for raw in (False, True):
            self.assertIsNone(poe2_is_essence_only({"IsUnscalable": raw}))
            self.assertIs(poe2_is_essence_only({"IsUnscalable": raw, "IsEssenceOnlyModifier": not raw}), not raw)

    def test_poe2_cooldown_bypass_is_independent_of_poe1(self):
        self.assertEqual(COOLDOWN_BYPASS_TYPES.NONE.value, 4)
        converter = GemConverter.__new__(GemConverter)
        level = {"Cooldown": 1000, "StoredUses": 0, "CostMultiplier": 100, "Reservation": 0}
        for raw, name in enumerate(
            ("expend_endurance_charge", "expend_frenzy_charge", "expend_power_charge", "unknown", None), 1
        ):
            with self.subTest(raw=raw):
                result = converter._convert_gepl({}, dict(level, CooldownBypassType=raw), True)
                if name is None:
                    self.assertNotIn("cooldown_bypass_type", result)
                else:
                    self.assertEqual(result["cooldown_bypass_type"], name)

    def test_poe2_component_owners_and_flask_properties(self):
        item = {
            "Id": "example",
            "Name": "Flask",
            "InheritsFrom": "base",
            "ModDomain": None,
            "ItemClass": {"Id": "Flasks"},
            "ItemVisualIdentity": {"Id": "flask", "DDSFile": ""},
            "Width": 1,
            "Height": 2,
            "DropLevel": 1,
            "Implicit_Mods": [],
            "Tags": [],
        }
        reader = {
            "BaseItemTypes.dat64": [item],
            "ItemInherentSkills.dat64": [],
            "Flasks.dat64": [{"BaseItemType": item, "LifePerUse": 50, "ManaPerUse": 0, "RecoveryTime": 30}],
            "ComponentCharges.dat64": [{"BaseItemTypesKey": item, "MaxCharges": 75, "PerCharge": 10}],
        }
        for table in ("AttributeRequirements", "ArmourTypes", "ShieldTypes", "WeaponTypes", "CurrencyItems"):
            reader[f"{table}.dat64"] = [{"BaseItemType": {"Id": "other"}}]
        caches = {base_items.ITFileCache: {"base.it": {"Base": {"tag": []}}}}
        with patch.object(base_items, "write_json") as write, patch.object(base_items, "write_any_json"):
            base_items.base_items(None, "", reader, "English", caches).write()
        result = write.call_args_list[0].args[0]["example"]
        self.assertNotIn("grants_buff", result)
        self.assertEqual(
            result["properties"], {"life_per_use": 50, "duration": 30, "charges_max": 75, "charges_per_use": 10}
        )

    def test_poe2_weapon_and_currency_use_physical_columns(self):
        weapon = {"CritChance": 5, "Speed": 1000, "DamageMin": 1, "DamageMax": 3, "RangeMax": 10}
        currency = {
            "StackSize": 10,
            "Directions": "",
            "Description": "",
            "FullStack_BaseItemType": {"Id": "combined"},
            "CurrencyTab_StackSize": 100,
        }
        properties = {}
        base_items._convert_weapon_properties(weapon, properties)
        self.assertEqual(properties["critical_strike_chance"], 5)
        base_items._convert_currency_properties(currency, properties)
        self.assertEqual(properties["full_stack_turns_into"], "combined")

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
