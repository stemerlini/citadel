"""The datasheet library: filing, parameters, the fetch flow (offline) and the handover."""

import json

import httpx
import pytest

from citadel import thermal
from citadel.config import Config, DatasheetsConfig
from citadel.datasheet import (
    DatasheetError,
    Datasheets,
    detect_manufacturer,
    family,
    identify,
    manufacturer_key,
)
from citadel.datasheet_fetch import Fetcher, lines_from
from citadel.index import Index
from citadel.library import Library

THERMAL_PAGE = [
    "TPS7A4501  Adjustable LDO   SLVS720F - June 2015",
    "The TPS7A4501 is a low-noise LDO. The TPS7A4501 is stable. Order TPS7A4501DCQR.",
    "Thermal information, JESD51-7",
    "RthJA   Junction-to-ambient thermal resistance   34.7 C/W",
    "RthJB   Junction-to-board thermal resistance   6.6 C/W",
    "RthJC(top)  Junction-to-case (top) resistance  45.1 C/W   52.0 C/W",
]

ONSEMI_PAGE = """ MAXIMUM RATINGS
 Power Dissipation and Thermal Characteristics
   Case 318H (SOT−223)
     Power Dissipation (Note 2)                         PD          Internally Limited       W
     Thermal Resistance, Junction−to−Ambient, Minimum Size Pad    RqJA      160       °C/W
     Thermal Resistance, Junction−to−Case                 RqJC           15       °C/W
   Case 369A (DPAK)
     Thermal Resistance, Junction−to−Case                 RqJC          6.0       °C/W
 Maximum Die Junction Temperature Range     TJ     −55 to 150      °C
 Storage Temperature Range                  Tstg   −65 to 150      °C
 Operating Ambient Temperature Range        TA                       °C
"""
ONSEMI_COVER = "NCP1117\n© Semiconductor Components Industries, LLC, 2017\nAugust, 2021 − Rev. 31\n"


def pdf(*pages: list[str], tag: str = "") -> bytes:
    """A small text PDF: one list of lines per page."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>"]
    count = len(pages)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(count))
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {count} >>")
    for number, lines in enumerate(pages):
        content = "BT /F1 9 Tf 40 780 Td 12 TL " + " ".join(
            f"({line.replace('(', chr(92) + '(').replace(')', chr(92) + ')')}) '" for line in lines
        )
        content += f" ET % {tag}"
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents "
            f"{4 + 2 * number} 0 R /Resources << /Font << /F1 << /Type /Font /Subtype /Type1 "
            "/BaseFont /Helvetica >> >> >> >>"
        )
        objects.append(f"<< /Length {len(content)} >>\nstream\n{content}\nendstream")
    out = "%PDF-1.4\n"
    for number, body in enumerate(objects, start=1):
        out += f"{number} 0 obj\n{body}\nendobj\n"
    return (out + "trailer\n<< /Root 1 0 R >>\n%%EOF\n").encode("latin-1")


@pytest.fixture
def setup(tmp_path):
    config = Config(
        library_entries=[
            {"path": str(tmp_path / "Citadel-datasheets")},
            {"path": str(tmp_path / "Citadel-personal")},
        ],
        datasheets=DatasheetsConfig(
            digikey_client_id="id", digikey_client_secret="secret", mouser_api_key="mkey"
        ),
    )
    for library in config.libraries():
        library.init()
    index = Index(tmp_path / "index.db", config.libraries())
    return config, index, Datasheets(config, index), tmp_path


def test_thermal_table_takes_single_values_and_leaves_columns():
    found, skipped = thermal.parse(["cover page", "\n".join(THERMAL_PAGE)])
    values = {p["name"]: p for p in found}
    assert values["theta_ja"]["value"] == 34.7 and values["theta_ja"]["page"] == 2
    assert values["theta_jb"]["condition"] == "JESD51-7" and values["theta_jb"]["unit"] == "K/W"
    assert "theta_jc_top" not in values and skipped[0]["name"] == "theta_jc_top"
    found, _ = thermal.parse(["Thermal metrics\nΨJT Junction-to-top 3.2 °C/W\nRθJB board 6.6 °C/W"])
    assert {p["name"] for p in found} == {"psi_jt", "theta_jb"}


PACKAGE_COLUMNS = """5.4 Thermal Information
                              TCAN33x           TCAN33x
 THERMAL METRIC(1)       D (SOIC)        DCN (SOT-23)       UNIT
                          8 PINS            8 PINS
 RθJA   Junction-to-ambient thermal resistance   114.4     154.4     °C/W
 RθJC(bot)   Junction-to-case (bottom) thermal resistance   N/A     N/A     °C/W
"""
TWO_TABLES = """Thermal Information (Dual)
 THERMAL METRIC(1)    DGK (VSSOP)    DSG (WSON)    UNIT
 RθJB   Junction-to-board thermal resistance   133.5   72.5   °C/W
 RθJC(bot)   Junction-to-case (bottom) thermal resistance   N/A   47.6   °C/W
Thermal Information (Single)
 THERMAL METRIC(1)    DBV (SOT-23)    DCK (SC70)    UNIT
 RθJB   Junction-to-board thermal resistance   200.1   113.2   °C/W
 RθJC(bot)   Junction-to-case (bottom) thermal resistance   N/A   N/A   °C/W
"""


def test_package_columns_follow_the_mpn_and_name_the_column():
    found, _ = thermal.parse(["cover", PACKAGE_COLUMNS], mpn="TCAN330GDCNT")
    values = {p["name"]: p for p in found}  # DCN, not D, though "D" is in the MPN too
    assert values["theta_ja"]["value"] == 154.4
    assert values["theta_ja"]["condition"].startswith("DCN (SOT-23)")
    assert "theta_jc_bot" not in values  # N/A in the chosen column
    found, skipped = thermal.parse(["cover", PACKAGE_COLUMNS], mpn="XYZ123")
    assert found == [] and {s["name"] for s in skipped} == {"theta_ja", "theta_jc_bot"}
    found, _ = thermal.parse(["cover", PACKAGE_COLUMNS], package="SOIC", mpn="XYZ123")
    assert found[0]["value"] == 114.4


def test_package_columns_ignore_tables_of_other_packages():
    found, _ = thermal.parse(["cover", TWO_TABLES], mpn="TLV7041DCKR")
    values = {p["name"]: p["value"] for p in found}
    assert values == {"theta_jb": 113.2}


def test_identify_and_family():
    text = "TPS7A4501-xx TPS7A4501 Texas Instruments SLVS720F revised June 2015 TPS7A4501DCQR"
    assert identify(text, "ab" * 32) == ("SLVS720F", "2015-06")
    assert identify("Rev. C, March 2020", "cd" * 32) == ("C", "2020-03")
    assert identify("no number here", "ef" * 32) == ("refefefef", "")
    assert family("TPS7A4501DCQR", text) == "TPS7A4501"


def test_filing_links_same_datasheet_and_serves_the_handover(setup):
    config, index, sheets, tmp = setup
    file = tmp / "ds.pdf"
    file.write_bytes(pdf(THERMAL_PAGE))
    status, key = sheets.file_pdf("TPS7A4501DCQR", file, "Texas Instruments", source="bom")
    assert (status, key) == ("filed", "ti-tps7a4501-slvs720f")
    assert sheets.file_pdf("TPS7A4501DCQT", file) == ("linked", key)
    assert sheets.find("tps7a4501-dcqt")["citekey"] == key
    sheets.extract_tables("TPS7A4501DCQR")
    data = sheets.handover("TPS7A4501DCQT")
    assert data["library"] == "datasheets" and data["revision"] == "SLVS720F"
    assert data["mpns"] == ["TPS7A4501DCQR", "TPS7A4501DCQT"]
    assert data["documents"][0]["pdf"].endswith("ti-tps7a4501-slvs720f.pdf")
    names = {p["name"]: p for p in data["parameters"]}
    assert names["theta_jb"]["value"] == 6.6 and names["theta_jb"]["by"] == "table-parser"
    assert names["theta_jb"]["state"] == "extracted" and names["theta_jb"]["page"] == 1
    json.dumps(data)


def test_parameters_are_validated_and_reviewed_ones_protected(setup):
    config, index, sheets, tmp = setup
    file = tmp / "ds.pdf"
    file.write_bytes(pdf(THERMAL_PAGE))
    sheets.file_pdf("TPS7A4501DCQR", file, "Texas Instruments")
    mpn = "TPS7A4501DCQR"
    good = dict(mpn=mpn, name="tj_max", value=125, unit="C", page=3, quote="Tj max 125 °C")
    stored = sheets.set_parameter(**good, by="copilot")
    assert stored["parameter"]["unit"] == "°C" and stored["warnings"] == []
    for bad in (
        dict(name="tj", value=1),
        dict(unit="K/W"),
        dict(quote=" "),
        dict(page=0),
        dict(value="hot"),
        dict(mpn="NOPE"),
    ):
        with pytest.raises(DatasheetError):
            sheets.set_parameter(**{**good, **bad})
    warned = sheets.set_parameter(**{**good, "value": 150})
    assert "does not show" in warned["warnings"][0]
    assert sheets.review(mpn, ["tj_max"]) == 1
    with pytest.raises(DatasheetError, match="reviewed"):
        sheets.set_parameter(**good)
    sheets.set_parameter(**good, override_review=True)
    assert sheets.handover(mpn)["parameters"][0]["state"] == "extracted"


def test_remove_parameter_drops_a_reviewed_value_by_name_or_condition(setup):
    config, index, sheets, tmp = setup
    file = tmp / "ds.pdf"
    file.write_bytes(pdf(THERMAL_PAGE))
    sheets.file_pdf("TPS7A4501DCQR", file, "Texas Instruments")
    mpn = "TPS7A4501DCQR"
    base = dict(mpn=mpn, name="theta_jc_bot", value=47.6, unit="K/W", page=7, quote="47.6 °C/W")
    sheets.set_parameter(**base, condition="WSON")
    sheets.set_parameter(**base, condition="VSSOP")
    sheets.review(mpn)
    assert sheets.remove_parameter(mpn, "theta_jc_bot", "WSON")
    remaining = [p["condition"] for p in sheets.handover(mpn)["parameters"]]
    assert "WSON" not in remaining and "VSSOP" in remaining
    assert sheets.remove_parameter(mpn, "theta_jc_bot", None)
    assert not sheets.remove_parameter(mpn, "theta_jc_bot", None)


def test_derating_ratings_are_accepted_with_their_units(setup):
    config, index, sheets, tmp = setup
    file = tmp / "ds.pdf"
    file.write_bytes(pdf(THERMAL_PAGE))
    sheets.file_pdf("TPS7A4501DCQR", file, "Texas Instruments")
    mpn = "TPS7A4501DCQR"
    base = dict(mpn=mpn, page=3, quote="rating")
    for name, value, unit in (
        ("v_max", 50, "V"),
        ("vcc_max", 6.5, "volts"),
        ("vcc_rec_max", 5.5, "V"),
        ("ecss_group", "10-09", ""),
    ):
        sheets.set_parameter(**base, name=name, value=value, unit=unit)
    with pytest.raises(DatasheetError):
        sheets.set_parameter(**base, name="v_max", value=50, unit="W")
    got = {p["name"]: p for p in sheets.handover(mpn)["parameters"]}
    assert got["vcc_max"]["unit"] == "V" and got["vcc_max"]["value"] == 6.5
    assert got["ecss_group"]["value"] == "10-09" and got["ecss_group"]["unit"] == ""


def bom(tmp, text):
    file = tmp / "bom.csv"
    file.write_text(text)
    return file


def test_bom_gives_one_line_per_distinct_mpn(tmp_path):
    file = bom(
        tmp_path,
        "Reference,Manufacturer Part Number,Manufacturer,Datasheet\n"
        "U1,TPS7A4501DCQR,Texas Instruments,\n"
        "U2,tps7a4501dcqr,,https://x.example/ds.pdf\n"
        "R1,,,\n"
        "U3,ADP1706,Analog Devices,\n",
    )
    lines = lines_from([str(file), "ADP1706", "LM317"])
    assert [line.mpn for line in lines] == ["TPS7A4501DCQR", "ADP1706", "LM317"]
    assert (
        lines[0].url == "https://x.example/ds.pdf" and lines[0].manufacturer == "Texas Instruments"
    )
    with pytest.raises(DatasheetError, match="no manufacturer part number"):
        lines_from([str(bom(tmp_path, "a,b\n1,2\n"))])


class Site:
    """The offline internet: DigiKey, Mouser and the manufacturer, recording what was asked."""

    def __init__(self, ds: bytes, blocked=("blocked.example",)):
        self.ds, self.blocked, self.requests = ds, blocked, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url).split("?")[0])
        host, path = request.url.host, request.url.path
        if host == "api.digikey.com" and path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "T0KEN"})
        if host == "api.digikey.com" and path.endswith("/productdetails"):
            assert request.headers["authorization"] == "Bearer T0KEN"
            return httpx.Response(
                200,
                json={
                    "Product": {
                        "ManufacturerProductNumber": "TPS7A4501DCQR",
                        "Manufacturer": {"Name": "Texas Instruments"},
                        "DatasheetUrl": "//www.ti.example/ds.pdf",
                        "ProductUrl": "https://www.digikey.example/p/1",
                        "ProductStatus": {"Status": "Active"},
                        "Parameters": [
                            {"ParameterText": "Package / Case", "ValueText": "SOT-223-5"},
                            {
                                "ParameterText": "Operating Temperature",
                                "ValueText": "-40°C ~ 125°C",
                            },
                        ],
                    }
                },
            )
        if host == "api.digikey.com" and path.endswith("/media"):
            return httpx.Response(200, json={"MediaLinks": []})
        if host == "api.mouser.com":
            return httpx.Response(200, json={"SearchResults": {"Parts": []}})
        if host in self.blocked:
            return httpx.Response(403, text="<html>bot check</html>")
        if path.endswith(".pdf"):
            return httpx.Response(200, content=self.ds)
        return httpx.Response(404)


def fetcher(setup, site, opened):
    config, index, sheets, _ = setup
    return Fetcher(config, sheets, transport=httpx.MockTransport(site), open_page=opened.append)


def test_fetch_tries_bom_then_digikey_and_keeps_parametrics(setup):
    config, index, sheets, tmp = setup
    site = Site(pdf(THERMAL_PAGE))
    opened = []
    fetch = fetcher(setup, site, opened)
    [line] = lines_from(["TPS7A4501DCQR"])
    line.url = "https://blocked.example/ds.pdf"
    line.manufacturer = "Texas Instruments"
    result = fetch.fetch(line)
    assert (result.status, result.source) == ("filed", "digikey")
    assert opened == []
    assert site.requests[0] == "https://blocked.example/ds.pdf"  # the BOM's URL goes first
    assert not any("mouser" in r for r in site.requests)  # not needed once DigiKey gave it
    data = sheets.handover("TPS7A4501DCQR")
    assert data["distributor"]["package"] == "SOT-223-5"
    assert data["distributor"]["lifecycle"] == "Active"
    assert {p["name"] for p in data["parameters"]} >= {"theta_ja", "theta_jb"}
    assert fetch.fetch(line).status == "exists"
    assert "secret" not in json.dumps(data) and "mkey" not in json.dumps(data)


def test_blocked_site_opens_the_page_and_the_saved_file_is_filed_next_time(setup):
    config, index, sheets, tmp = setup
    config.datasheets = DatasheetsConfig()  # no distributor keys
    site = Site(pdf(THERMAL_PAGE))
    opened = []
    fetch = fetcher(setup, site, opened)
    [line] = lines_from(["LT3045"])
    line.url = "https://blocked.example/lt3045.pdf"
    result = fetch.fetch(line)
    assert result.status == "manual" and opened == [line.url]
    assert str(sheets.library.inbox) in result.reason

    saved = sheets.library.inbox / "LT3045_datasheet.pdf"
    saved.write_bytes(pdf(THERMAL_PAGE, tag="saved by the user"))
    again = fetch.fetch(line)
    assert (again.status, again.source) == ("filed", "inbox")
    assert not saved.exists() and sheets.find("LT3045")


def test_nothing_found_says_why(setup):
    config, index, sheets, tmp = setup
    config.datasheets = DatasheetsConfig()
    fetch = fetcher(setup, Site(b""), [])
    result = fetch.fetch(lines_from(["XYZ123"])[0])
    assert result.status == "not-found" and "key" in result.reason


def test_datasheet_library_is_flat_and_never_the_default(setup):
    config, index, sheets, tmp = setup
    assert config.libraries()[0].name == "personal"
    root = tmp / "Citadel-datasheets"
    assert sorted(p.name for p in root.iterdir() if p.is_dir()) == ["_attachments", "_inbox"]
    assert Library(root).check() == []


async def test_agent_reads_and_writes_through_mcp(setup, config_file, index_file, capsys):
    from citadel.__main__ import main
    from citadel.mcp_server import build_server

    config, index, sheets, tmp = setup
    file = tmp / "ds.pdf"
    file.write_bytes(pdf(THERMAL_PAGE))
    sheets.file_pdf("TPS7A4501DCQR", file, "Texas Instruments")
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text(
        f'[[libraries]]\npath = "{tmp / "Citadel-personal"}"\n'
        f'[[libraries]]\npath = "{tmp / "Citadel-datasheets"}"\n'
    )
    server = build_server()

    async def call(tool, **arguments):
        result = await server.call_tool(tool, arguments)
        assert not result.is_error, result
        return json.loads(result.content[0].text)

    stored = await call(
        "datasheet_set_parameter",
        mpn="TPS7A4501DCQR",
        name="tj_max",
        value=125,
        unit="°C",
        page=4,
        quote="Tj 125 °C",
        by="copilot",
    )
    assert stored["parameter"]["state"] == "extracted"
    refused = await call(
        "datasheet_set_parameter",
        mpn="TPS7A4501DCQR",
        name="x",
        value=1,
        unit="",
        page=1,
        quote="q",
    )
    assert refused["status"] == "error"
    data = await call("datasheet", mpn="tps7a4501dcqr")
    assert data["citekey"] == "ti-tps7a4501-slvs720f"
    assert any(p["name"] == "tj_max" and p["by"] == "copilot" for p in data["parameters"])
    assert (await call("datasheet", mpn="NOPE"))["status"] == "error"

    with pytest.raises(SystemExit) as exit_info:
        main(["datasheet", "get", "TPS7A4501DCQR", "--json"])
    assert exit_info.value.code == 0
    assert json.loads(capsys.readouterr().out)["citekey"] == "ti-tps7a4501-slvs720f"


async def test_tui_reviews_parameters(setup, monkeypatch):
    from citadel.tui.app import Citadel
    from citadel.tui.screens import ParametersScreen

    config, index, sheets, tmp = setup
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp / "run"))
    file = tmp / "ds.pdf"
    file.write_bytes(pdf(THERMAL_PAGE))
    sheets.file_pdf("TPS7A4501DCQR", file, "Texas Instruments")
    sheets.extract_tables("TPS7A4501DCQR")
    app = Citadel(config=config, index=index)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        app.query_one("#refs").move_cursor(row=0)
        await pilot.press("p")
        await pilot.pause()
        assert isinstance(app.screen, ParametersScreen)
        await pilot.press("A")
        await pilot.pause()
        states = {p["state"] for p in sheets.handover("TPS7A4501DCQR")["parameters"]}
        assert states == {"reviewed"}


def values(found):
    return {(f["name"], f["value"]) for f in found}


def test_onsemi_layout_description_first_q_for_theta_sections_and_ranges():
    _, skipped = thermal.parse(["cover", ONSEMI_PAGE])
    assert {s["name"] for s in skipped} == {"theta_jc"}  # two packages, none chosen
    found, _ = thermal.parse(["cover", ONSEMI_PAGE], package="DPAK")
    assert values(found) == {
        ("theta_jc", 6.0),
        ("tj_max", 150.0),
        ("t_stg_min", -65.0),
        ("t_stg_max", 150.0),
    }
    assert {f["condition"] for f in found if f["name"] == "theta_jc"} == {"DPAK"}
    found, _ = thermal.parse(["cover", ONSEMI_PAGE], package="SOT-223")
    assert {("theta_jc", 15.0), ("theta_ja", 160.0)} <= values(found)


def test_temperature_ranges_keep_en_dash_and_minus_signs_and_refuse_inverted_pairs():
    page = (
        "Tstg Storage Temperature \u201355 to 175 \u00b0C\n"
        "Operating temperature from \u221240\u00b0C to +125\u00b0C\n"
    )
    found, skipped = thermal.parse([page])
    assert values(found) == {
        ("t_stg_min", -55.0),
        ("t_stg_max", 175.0),
        ("t_op_min", -40.0),
        ("t_op_max", 125.0),
    }
    assert not skipped
    found, skipped = thermal.parse(["Storage temperature 55 to -40 \u00b0C"])
    assert not found
    assert len(skipped) == 1


def test_minus_sign_separated_from_its_number_by_a_space_is_still_negative():
    for line in (
        "Storage temperature range \u2212 65 to +150 \u00b0C",
        "Storage temperature \u2013 65\u00b0C to 150\u00b0C",
        "Storage temperature range - 65 to 150 \u00b0C",
    ):
        found, _ = thermal.parse([line])
        assert values(found) == {("t_stg_min", -65.0), ("t_stg_max", 150.0)}, line


def test_revision_history_ranges_are_not_device_limits():
    bullet = (
        "\u2022 Typo corrections in Options: Maximum operating temperature range: "
        "From +85\u00b0C to +95\u00b0C for IT"
    )
    assert thermal.parse([bullet])[0] == []
    history = "Revision history\nRev. B\nOperating temperature range 10 to 95 \u00b0C\n"
    assert thermal.parse([history])[0] == []
    found, _ = thermal.parse(["Operating temperature range \u201340 to 85 \u00b0C"])
    assert values(found) == {("t_op_min", -40.0), ("t_op_max", 85.0)}


def test_identify_onsemi_manufacturer_and_comma_date():
    assert identify(ONSEMI_COVER, "ab" * 32) == ("31", "2021-08")
    assert detect_manufacturer(ONSEMI_COVER) == "onsemi"
    assert detect_manufacturer("Maximum ratings") == ""
    assert manufacturer_key("Semiconductor Components Industries, LLC") == "onsemi"
