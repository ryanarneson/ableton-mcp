"""find_plugins: ask once whether the third-party plugins a build needs are
installed on the machine running Live, before anything is built.

A name matches a plugin whose browser name is the same once case, spaces,
hyphens and a file extension are ignored. A plugin that merely contains the
name is not a match: "SPAN" must not be found because "Lifespan" exists."""
import types

import pytest

from tests.fake_live_set import live, policy, run  # noqa: F401  (fixtures)


class Item:
    def __init__(self, name, children=(), loadable=None):
        self.name, self.children = name, list(children)
        self.is_loadable = not children if loadable is None else loadable
        self.uri = "query:Plugins#" + name.replace(" ", "%20")


@pytest.fixture
def browser(live):
    rs, inst, song = live
    plugins = Item("Plug-Ins", [
        Item("VST3", [
            Item("Valhalla DSP, LLC", [Item("ValhallaSupermassive"), Item("ValhallaVintageVerb")]),
            Item("FabFilter", [Item("FabFilter Pro-R"), Item("FabFilter Pro-Q 3")]),
            Item("Vital Audio", [Item("Vital")]),
            Item("Other", [Item("Lifespan"), Item("RX 950")]),
        ]),
        Item("VST", [Item("Vital.dll")]),
    ])
    inst.application = lambda: types.SimpleNamespace(browser=types.SimpleNamespace(plugins=plugins))
    return inst, plugins


def test_each_name_is_reported_found_or_missing(browser):
    inst, _ = browser
    result = run(inst, "find_plugins", names=["Vital", "Valhalla Supermassive", "PaulXStretch"])
    assert [(p["name"], p["found"]) for p in result["plugins"]] == [
        ("Vital", True), ("Valhalla Supermassive", True), ("PaulXStretch", False)]
    assert result["missing"] == ["PaulXStretch"] and result["complete"] is True


def test_a_match_says_where_it_is_and_how_to_load_it(browser):
    inst, _ = browser
    found = run(inst, "find_plugins", names=["fabfilter pro-r"])["plugins"][0]["matches"]
    assert found == [{"name": "FabFilter Pro-R", "path": "plugins/VST3/FabFilter/FabFilter Pro-R",
                      "uri": "query:Plugins#FabFilter%20Pro-R"}]


def test_every_format_of_a_plugin_is_listed(browser):
    inst, _ = browser
    matches = run(inst, "find_plugins", names=["Vital"])["plugins"][0]["matches"]
    assert [m["path"] for m in matches] == ["plugins/VST3/Vital Audio/Vital", "plugins/VST/Vital.dll"]


@pytest.mark.parametrize("name", ["SPAN", "RX", "Valhalla", "Pro-Q"])
def test_part_of_a_name_is_not_a_match(browser, name):
    inst, _ = browser
    result = run(inst, "find_plugins", names=[name])
    assert result["missing"] == [name]


def test_a_folder_is_not_a_plugin(browser):
    inst, _ = browser
    assert run(inst, "find_plugins", names=["FabFilter"])["missing"] == ["FabFilter"]


def test_a_search_cut_short_says_so_and_names_nothing_as_missing(browser):
    inst, plugins = browser
    plugins.children.append(Item("More", [Item("Filler %d" % i) for i in range(6000)]))
    result = run(inst, "find_plugins", names=["Vital", "Zebra"])
    assert result["complete"] is False and result["reason"] == "node_limit"
    assert result["missing"] == [] and result["not_found_so_far"] == ["Zebra"]


@pytest.mark.parametrize("names", [[], ["x"] * 65, [""], [3], "Vital"])
def test_bad_name_lists_are_refused(browser, names):
    inst, _ = browser
    with pytest.raises(RuntimeError, match="names"):
        run(inst, "find_plugins", names=names)


def test_a_name_that_is_not_found_lists_plugins_with_similar_names(browser):
    inst, _ = browser
    result = run(inst, "find_plugins", names=["FabFilter Pro-Q", "Vital", "Zebra"])
    similar = {plugin["name"]: plugin.get("similar") for plugin in result["plugins"]}
    assert similar == {"FabFilter Pro-Q": ["FabFilter Pro-Q 3"], "Vital": None, "Zebra": []}
    assert result["missing"] == ["FabFilter Pro-Q", "Zebra"]        # similar is a hint, not a match
