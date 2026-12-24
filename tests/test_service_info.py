import copy
import json

import pytest

from test_assistant_credentials import database  # noqa: F401 - the synthetic store the app modules import against
import myai.assistant  # noqa: F401 - loads the modules in their usual order
from myai.assistant_providers import _PROVIDER_SPECS
from myai.product_profile import load_product_profile
from myai.search_settings import CHOICES
from myai.service_info import DEFAULT_PATH, ServiceInfoError, load_service_info, _validate

PLACEHOLDER = "Weiterer Anbieter mit eigenem Schlüssel"


def _services():
    return {service["id"]: service for service in load_service_info()["dienste"]}


def test_every_provider_has_group_facts_sources_and_date():
    services = _services()
    profile = load_product_profile()
    providers = profile["model_providers"] + profile["advanced_model_providers"]
    assert len(providers) == 18
    for provider in providers:
        service = services[provider["id"]]
        assert service["gruppe"] in {"ki-konto", "ki-hersteller", "ki-geraet"}
        assert provider["description"] == service["liefert"] != PLACEHOLDER
        assert service["links"]["datenschutz"] and service["links"]["preise"]
        assert service["quellen"] and service["geprueft"]
    # What the provider list sends to the browser says the same as the card.
    for key, spec in _PROVIDER_SPECS.items():
        if key in services:
            assert spec["description"] == services[key]["liefert"], key
    assert {"local", "custom"} <= services.keys()
    assert all(services[key]["gruppe"] == "ki-geraet" for key in ("local", "custom"))


def test_every_search_service_is_described_in_its_own_group():
    services = _services()
    for choice in CHOICES:
        service = services["openrouter-suche" if choice == "openrouter" else choice]
        assert service["gruppe"] == "suche-dienste"
    assert services["openrouter-suche"]["konto_von"] == "openrouter"


def test_the_three_levels_are_only_claimed_where_they_hold():
    services = _services()
    on_device = {key for key, service in services.items() if service["datenschutz"]["stufe"] == "geraet"}
    assert on_device == {"local"}
    # Open source is only claimed for software that is: Ollama on this device and SearXNG.
    assert {key for key, service in services.items() if service["open_source"]["wert"] == "ja"} == {"local", "searxng"}
    # Free of cost is a cost kind of its own, never implied by open source.
    assert not any(cost["art"] == "kostenlos" for key in ("openai", "anthropic") for cost in services[key]["kosten"])


def test_nothing_is_recommended():
    text = DEFAULT_PATH.read_text(encoding="utf-8").lower()
    for word in ("empfohlen", "empfehle", "beste ", "unser favorit"):
        assert word not in text


def _broken(change):
    data = copy.deepcopy(load_service_info())
    change(data["dienste"][0])
    return data


@pytest.mark.parametrize(
    "change",
    [
        lambda s: s.pop("geprueft"),
        lambda s: s.__setitem__("geprueft", "gestern"),
        lambda s: s["links"].pop("preise"),
        lambda s: s.__setitem__("quellen", []),
        lambda s: s["datenschutz"].__setitem__("stufe", "gut"),
        lambda s: s["datenschutz"].__setitem__("stufe", "haengt_ab"),
        lambda s: s["kosten"].__setitem__(0, {"art": "kostenlos_bis", "detail": ""}),
        lambda s: s["links"].__setitem__("preise", "http://example.invalid"),
        lambda s: s.__setitem__("gruppe", "unbekannt"),
    ],
)
def test_incomplete_facts_are_refused(change):
    with pytest.raises(ServiceInfoError):
        _validate(json.loads(json.dumps(_broken(change))))
