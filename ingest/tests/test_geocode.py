import pytest

from ingest.geocode import GeocodeError, bbox_span_km, geocode


def _fake_get(payload):
    def fake_get(*args, **kwargs):
        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return payload

        return Response()

    return fake_get


@pytest.fixture
def london_response():
    return [
        {
            "name": "London",
            "lat": "51.5072",
            "lon": "-0.1276",
            # Nominatim order: south, north, west, east.
            "boundingbox": ["51.28", "51.70", "-0.51", "0.33"],
            "address": {"country_code": "gb", "country": "United Kingdom"},
            "display_name": "London, Greater London, England, United Kingdom",
        }
    ]


@pytest.fixture
def italy_response():
    return [
        {
            "name": "Italy",
            "lat": "42.6384",
            "lon": "12.6743",
            "boundingbox": ["35.29", "47.09", "6.63", "18.78"],
            "address": {"country_code": "it"},
            "display_name": "Italy",
        }
    ]


def test_bbox_span_uses_latitude_for_width():
    width, height = bbox_span_km((51.28, -0.51, 51.70, 0.33))

    # 0.84 degrees of longitude at 51.5 N is about 58 km, not 93 km.
    assert width == pytest.approx(58.2, abs=0.5)
    assert height == pytest.approx(46.8, abs=0.5)


def test_geocode_accepts_london_by_default(tmp_path, london_response):
    result = geocode("London, UK", tmp_path, get=_fake_get(london_response))

    assert result.name == "London"
    assert result.country == "GB"
    assert result.country_name == "United Kingdom"
    assert result.bbox == (51.28, -0.51, 51.70, 0.33)


def test_geocode_rejects_a_country_sized_area(tmp_path, italy_response):
    with pytest.raises(GeocodeError, match="too large for a city"):
        geocode("Italy", tmp_path, get=_fake_get(italy_response))


def test_geocode_rejects_area_over_a_custom_limit(tmp_path, london_response):
    with pytest.raises(GeocodeError, match="58 x 47 km"):
        geocode("London, UK", tmp_path, get=_fake_get(london_response), max_span_km=30)


def test_geocode_allows_any_area_when_limit_disabled(tmp_path, italy_response):
    result = geocode("Italy", tmp_path, get=_fake_get(italy_response), max_span_km=None)

    assert result.country == "IT"


def test_missing_address_gives_empty_country_fields(tmp_path, italy_response):
    del italy_response[0]["address"]
    result = geocode("Italy", tmp_path, get=_fake_get(italy_response), max_span_km=None)

    assert result.country == ""
    assert result.country_name == ""


# ---- Photon backup (Nominatim refuses shared cloud hosts such as Render's free plan) ------

import requests  # noqa: E402

RÖTHENBACH = {  # Photon's real answer, Dec 2026
    "type": "Feature",
    "properties": {
        "osm_key": "place",
        "osm_value": "village",
        "type": "city",
        "name": "Röthenbach im Emmental",
        "county": "Emmental administrative district",
        "state": "Bern",
        "country": "Switzerland",
        "countrycode": "CH",
        "extent": [7.70847, 46.8895895, 7.8253972, 46.8010253],  # west, north, east, south
    },
    "geometry": {"type": "Point", "coordinates": [7.7435504, 46.8536951]},
}


class _Refused:
    status_code = 403

    def raise_for_status(self):
        raise requests.HTTPError("403 Forbidden", response=self)


def _photon_answer(features):
    class Answer:
        def raise_for_status(self):
            pass

        def json(self):
            return {"type": "FeatureCollection", "features": features}

    return Answer()


def test_photon_answers_when_nominatim_refuses(tmp_path):
    asked = []

    def get(url, params, headers, timeout):
        asked.append((url, params))
        return _photon_answer([RÖTHENBACH]) if "photon" in url else _Refused()

    geo = geocode("Röthenbach im Emmental, Switzerland", tmp_path, get=get, max_span_km=None)

    assert "nominatim" in asked[0][0] and "photon" in asked[1][0]
    assert asked[1][1]["layer"] == "city", "settlements only, as with Nominatim"
    assert geo.name == "Röthenbach im Emmental"
    assert (geo.country, geo.country_name) == ("CH", "Switzerland")
    assert geo.kind == "village"
    assert geo.bbox == (46.8010253, 7.70847, 46.8895895, 7.8253972), "south, west, north, east"
    assert (geo.lat, geo.lon) == (46.8536951, 7.7435504)

    # Cached like a Nominatim answer: no new request for the same city.
    geocode("Röthenbach im Emmental, Switzerland", tmp_path, get=get, max_span_km=None)
    assert len(asked) == 2


def test_open_search_on_photon_finds_countries(tmp_path):
    japan = {
        "properties": {
            "osm_key": "place",
            "osm_value": "country",
            "type": "country",
            "name": "Japan",
            "countrycode": "JP",
            "country": "Japan",
            "extent": [122.7, 45.7, 154.2, 20.2],
        },
        "geometry": {"coordinates": [139.2, 36.6]},
    }
    seen = []

    def get(url, params, headers, timeout):
        seen.append(params)
        return _photon_answer([japan]) if "photon" in url else _Refused()

    geo = geocode("japan", tmp_path, get=get, max_span_km=None, settlements_only=False)
    assert geo.kind == "country", "so the app can say 'japan is a country, not a city'"
    assert "layer" not in seen[1]


def test_nothing_found_on_photon_is_not_a_city(tmp_path):
    def get(url, params, headers, timeout):
        return _photon_answer([]) if "photon" in url else _Refused()

    with pytest.raises(GeocodeError):
        geocode("Qwxzvillage", tmp_path, get=get)


def test_both_services_down_is_a_request_error(tmp_path):
    def get(url, params, headers, timeout):
        raise requests.ConnectionError("offline")

    with pytest.raises(requests.RequestException):
        geocode("Berlin", tmp_path, get=get)


def test_a_point_without_an_area_gets_a_small_box():
    from ingest.geocode import photon_to_nominatim

    point = {
        "properties": {"osm_key": "place", "osm_value": "hamlet", "name": "Tiny"},
        "geometry": {"coordinates": [10.0, 50.0]},
    }
    r = photon_to_nominatim(point)
    south, north, west, east = (float(v) for v in r["boundingbox"])
    assert south < 50.0 < north and west < 10.0 < east
    assert r["address"]["country_code"] == "" and r["addresstype"] == "hamlet"


def test_why_names_the_refusal():
    from ingest.geocode import why

    assert why(requests.HTTPError("x", response=_Refused())) == "HTTP 403"
    assert why(requests.ConnectionError("offline")) == "ConnectionError"


# ---- A part of a city is not the city (Nominatim's real answers, Dec 2026) ----------------


def _hit(name, kind, importance, lat, lon, code):
    return {
        "name": name,
        "addresstype": kind,
        "importance": importance,
        "lat": str(lat),
        "lon": str(lon),
        "boundingbox": [str(lat - 0.03), str(lat + 0.03), str(lon - 0.05), str(lon + 0.05)],
        "address": {"country_code": code},
        "display_name": name,
    }


def _nominatim_with(hits):
    """Nominatim, which sends back no more results than it was asked for."""

    def get(url, params, headers, timeout):
        return _fake_get(hits[: params["limit"]])()

    return get


def test_nis_is_the_city_not_one_of_its_neighbourhoods(tmp_path):
    hits = [
        _hit("Ниш (Медијана)", "neighbourhood", 0.48, 43.3163, 21.9212, "rs"),
        _hit("Ниш (Палилула)", "suburb", 0.38, 43.3084, 21.8953, "rs"),
        _hit("Niš", "city", 0.64, 43.3211, 21.8959, "rs"),
        _hit("Ниш", "hamlet", 0.13, 44.5, 20.5, "rs"),
    ]
    geo = geocode("Nis, Serbia", tmp_path, get=_nominatim_with(hits))

    assert (geo.name, geo.kind) == ("Niš", "city")


def test_brooklyn_is_still_the_famous_one_not_a_village(tmp_path):
    hits = [
        _hit("Brooklyn", "suburb", 0.74, 40.6526, -73.9497, "us"),
        _hit("Brooklyn", "village", 0.46, 41.4398, -81.7354, "us"),
    ]
    geo = geocode("Brooklyn", tmp_path, get=_nominatim_with(hits))

    assert geo.kind == "suburb"
