# MEI to RDF/Turtle conversion
# Ontologies: CIDOC CRM v7.1.3 + LRMoo v1.0 + CRMdig v5.0 + HDTO

import calendar
import glob
import os
import re
import unicodedata
from datetime import date
from decimal import Decimal
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5

from lxml import etree
from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, RDFS, XSD


# =============================================================================
# Configuration
# =============================================================================

INPUT_DIR = "mei_files"
OUTPUT = "output.ttl"
PROJECT = "PlaceMUS XR"
DISCIPLINE = {"name": "cultural heritage", "identifier": "https://www.wikidata.org/wiki/Q210272"}

CRM    = Namespace("http://www.cidoc-crm.org/cidoc-crm/")
LRM    = Namespace("http://iflastandards.info/ns/lrm/lrmoo/")
CRMdig = Namespace("http://www.cidoc-crm.org/extensions/crmdig/")
HDTO   = Namespace("http://isl.ics.forth.gr/ontology/echoes/")
BASE   = Namespace("http://placemus.eu/")
WDPAGE = Namespace("https://www.wikidata.org/wiki/")
GEO    = Namespace("http://www.opengis.net/ont/geosparql#")
WGS84  = Namespace("http://www.w3.org/2003/01/geo/wgs84_pos#")

PREFIXES = {"crm": CRM, "lrm": LRM, "crmdig": CRMdig, "hdto": HDTO, "placemus": BASE, "wdpage": WDPAGE}

MEI_NS = "http://www.music-encoding.org/ns/mei"


# =============================================================================
# Reading the MEI header
# =============================================================================

def _parse_mei(filepath: str):
    parser = etree.XMLParser(recover=True)
    return etree.parse(filepath, parser).getroot()

def _text(el) -> str | None:
    if el is None:
        return None
    t = " ".join("".join(el.itertext()).split())
    return t if t else None

def _find(root, *xpaths: str):
    for xpath in xpaths:
        results = root.xpath(xpath, namespaces={"mei": MEI_NS})
        if results:
            return results[0]
    return None

def _findall(root, xpath: str) -> list:
    return root.xpath(xpath, namespaces={"mei": MEI_NS})


# ---- File name ----

def _extract_file_id(filepath: str) -> str:
    return os.path.splitext(os.path.basename(filepath))[0]

def _extract_work_url(filepath: str) -> str | None:
    m = re.search(r"_ID_(\d+)_", os.path.basename(filepath))
    if m:
        return f"https://ricercardatalab.cesr.univ-tours.fr/fr/search/works/{m.group(1)}"
    return None


# ---- fileDesc/titleStmt and composer ----

def _extract_title(root) -> str | None:
    return _text(_find(root,
                       ".//mei:fileDesc/mei:titleStmt/mei:title[@type='main']",
                       ".//mei:fileDesc/mei:titleStmt/mei:title[not(@type)]"))

def _extract_composer(root) -> list[dict]:
    els = _findall(root, ".//mei:composer/mei:persName | .//mei:composer[not(mei:persName)]")
    return [{"name": _text(el), "auth_uri": el.get("auth.uri"),
             "auth_type": el.get("auth")} for el in els]


# ---- respStmt and funder ----

def _extract_mei_contributors(root) -> list[dict]:
    els = _findall(root, ".//mei:persName[@role='encoder' or @role='proofreader']")
    return [{"name": _text(el), "orcid": el.get("auth.uri"),
             "role": el.get("role")} for el in els]

def _extract_corp_name(root) -> dict:
    funder_els = _findall(root, ".//mei:funder/mei:corpName")
    return {
        "team":    {"name": _text(_find(root,
                                        ".//mei:titleStmt/mei:respStmt//mei:corpName[not(mei:corpName)]/mei:name",
                                        ".//mei:titleStmt/mei:respStmt/mei:corpName[not(mei:name)]"))},
        "funders": [{"name": _text(el), "auth_uri": el.get("auth.uri")} for el in funder_els],
    }


# ---- sourceDesc ----

def _extract_source_desc(root) -> dict:
    rism_el = _find(root, ".//mei:sourceDesc/mei:source/mei:bibl/mei:identifier[@auth='RISM']")
    imprint_settlement_el = _find(root, ".//mei:sourceDesc/mei:source/mei:bibl/mei:imprint/mei:settlement")
    return {
        "title_source":           _text(_find(root, ".//mei:sourceDesc/mei:source/mei:bibl/mei:title")),
        "RISM":                   rism_el.get("auth.uri") if rism_el is not None else None,
        "imprint_date":           _text(_find(root, ".//mei:sourceDesc/mei:source/mei:bibl/mei:imprint/mei:date")),
        "imprint_settlement":     _text(imprint_settlement_el),
        "imprint_settlement_uri": imprint_settlement_el.get("auth.uri") if imprint_settlement_el is not None else None,
    }

def _extract_phys_loc(root) -> str | None:
    return _text(_find(
        root,
        ".//mei:sourceDesc/mei:source/mei:bibl/mei:physLoc/mei:repository/mei:corpName",
    ))

def _extract_locus(root) -> dict:
    el = _find(root, ".//mei:sourceDesc/mei:source/mei:bibl/mei:locus")
    return {
        "label":       el.get("label") if el is not None else None,
        "folio_start": el.get("from")  if el is not None else None,
        "folio_end":   el.get("to")    if el is not None else None,
        "locus_text":  _text(el),
    }


# ---- creation ----

def _extract_creation_date(root) -> dict:
    date_el = _find(root, ".//mei:creation/mei:date")
    return {
        "date_notbefore": date_el.get("notbefore") if date_el is not None else None,
        "date_notafter":  date_el.get("notafter")  if date_el is not None else None,
        "date_cert":      date_el.get("cert")       if date_el is not None else None,
        "date_text":      _text(date_el),
    }

def _extract_creation_location(root) -> dict:
    settlement_el = _find(root, ".//mei:creation/mei:settlement")
    return {
        "settlement":     _text(settlement_el),
        "settlement_uri": settlement_el.get("auth.uri") if settlement_el is not None else None,
        "country":        _text(_find(root, ".//mei:creation/mei:country")),
    }


# ---- pubStmt/availability ----

def _extract_copyright(root) -> dict:
    text = _text(_find(root, ".//mei:pubStmt/mei:availability"))
    if not text:
        return {"text": None, "year": None, "holder": None}
    m = re.match(r"©\s*(\d{4})\s+(.+)", text.strip())
    if not m:
        return {"text": text, "year": None, "holder": None}
    return {"text": text, "year": m.group(1), "holder": m.group(2).strip()}


# ---- Whole header ----

def extract_header(filepath: str) -> dict:
    root = _parse_mei(filepath)
    return {
        "file_id":           _extract_file_id(filepath),
        "work_url":          _extract_work_url(filepath),
        "title":             _extract_title(root),
        "composer":          _extract_composer(root),
        "mei_contributors":  _extract_mei_contributors(root),
        "corp_name":         _extract_corp_name(root),
        "source_loc":        _extract_phys_loc(root),
        "source_desc":       _extract_source_desc(root),
        "locus":             _extract_locus(root),
        "creation_date":     _extract_creation_date(root),
        "creation_location": _extract_creation_location(root),
        "copyright":         _extract_copyright(root),
    }


# =============================================================================
# Utilities
# =============================================================================

def _is_filled(value) -> bool:
    if isinstance(value, dict):
        return any(_is_filled(item) for item in value.values())
    if isinstance(value, list):
        return any(_is_filled(item) for item in value)
    return value not in (None, "")


def _q(s: str) -> str:
    ascii_s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return quote(ascii_s.replace(" ", "_"), safe="'")


def _decimal(value) -> Literal:
    return Literal(Decimal(str(value)), datatype=XSD.decimal)


def _iri(value: str, what: str) -> URIRef:
    if not re.fullmatch(r"https?://\S+", value):
        raise ValueError(f"{what} must be a full IRI (http:// or https://), got {value!r}")
    return URIRef(value)


# =============================================================================
# Shapes shared by the three pipelines
# =============================================================================

# ---- pmsh:Type (crm:E55_Type) ----

def _add_type(g: Graph, type_uri: URIRef, label: str) -> None:
    g.add((type_uri, RDF.type, CRM.E55_Type))
    g.add((type_uri, RDFS.label, Literal(label)))


def _add_vocabulary_type(g: Graph, value: dict, what: str, class_uri: URIRef = CRM.E55_Type) -> URIRef | None:
    name, identifier = value.get("name"), value.get("identifier")
    if not name and not identifier:
        return None
    if not name or not identifier:
        raise ValueError(f"{what} needs both a name and an identifier")
    concept_uri = _iri(identifier, f"{what}.identifier")
    g.add((concept_uri, RDF.type, class_uri))
    g.add((concept_uri, RDFS.label, Literal(name)))
    return concept_uri


# ---- pmsh:Title (crm:E35_Title) ----

def _add_title(g: Graph, subject_uri: URIRef, title: str, title_uri: URIRef | None = None) -> None:
    title_uri = title_uri or URIRef(f"{subject_uri}#title")
    g.add((title_uri, RDF.type, CRM.E35_Title))
    g.add((title_uri, CRM.P190_has_symbolic_content, Literal(title)))
    g.add((subject_uri, CRM.P102_has_title, title_uri))


# ---- pmsh:TimeSpan (crm:E52_Time-Span) ----

def _date_bounds(value: str) -> tuple[Literal, Literal]:
    if re.fullmatch(r"\d{4}", value):
        year = Literal(value, datatype=XSD.gYear)
        return year, year
    if re.fullmatch(r"\d{4}-\d{2}", value):
        year, month = int(value[:4]), int(value[5:])
        last_day = calendar.monthrange(year, month)[1]
        return Literal(date(year, month, 1)), Literal(date(year, month, last_day))
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        day = Literal(date.fromisoformat(value))
        return day, day
    raise ValueError(f"unsupported date {value!r}, expected YYYY, YYYY-MM or YYYY-MM-DD")


def _add_time_span(g: Graph, event_uri: URIRef, begin: Literal | None, end: Literal | None, label: str) -> None:
    time_span_uri = URIRef(f"{event_uri}#time-span")
    g.add((time_span_uri, RDF.type, CRM["E52_Time-Span"]))
    if begin is not None:
        g.add((time_span_uri, CRM.P82a_begin_of_the_begin, begin))
    if end is not None:
        g.add((time_span_uri, CRM.P82b_end_of_the_end, end))
    g.add((time_span_uri, RDFS.label, Literal(label)))
    g.add((event_uri, CRM["P4_has_time-span"], time_span_uri))


# ---- pmsh:Place (crm:E53_Place), with pmsh:PreferredIdentifier for GeoNames and pmsh:Space ----

# GeoNames URLs from the MEI normalized to https://sws.geonames.org/<id>/, the form used by the A/V and 3D sidecars
_GEONAMES_RE = re.compile(r"^https?://(?:www\.)?geonames\.org/(\d+)(?:/.*)?$")

def _normalize_geonames(uri: str | None) -> str | None:
    m = _GEONAMES_RE.match(uri) if uri else None
    return f"https://sws.geonames.org/{m.group(1)}/" if m else uri


def _add_place(g: Graph, place: dict) -> URIRef | None:
    name = place.get("name")
    if not name:
        if _is_filled(place):
            raise ValueError("a place is filled in but its name is missing")
        return None

    identifier = place.get("identifier")
    place_uri = _iri(identifier, f"identifier of place {name!r}") if identifier else BASE[f"place/{_q(name)}"]
    g.add((place_uri, RDF.type, CRM.E53_Place))
    g.add((place_uri, RDFS.label, Literal(name)))

    geonames = place.get("geonames")
    if geonames:
        geonames_uri = _iri(geonames, f"geonames of place {name!r}")
        if geonames_uri != place_uri:
            g.add((geonames_uri, RDF.type, CRM.E42_Identifier))
            g.add((geonames_uri, RDFS.label, Literal(geonames)))
            g.add((place_uri, CRM.P48_has_preferred_identifier, geonames_uri))

    lat, long = place.get("lat"), place.get("long")
    if lat is not None and long is not None:
        space_uri = BASE[f"space_primitive/{_q(name)}"]
        g.add((space_uri, RDF.type, CRM.E94_Space_Primitive))
        g.add((space_uri, GEO.asWKT, Literal(f"POINT({long} {lat})", datatype=GEO.wktLiteral)))
        g.add((space_uri, WGS84.lat, _decimal(lat)))
        g.add((space_uri, WGS84.long, _decimal(long)))
        g.add((place_uri, CRM.P171_at_some_place_within, space_uri))
    return place_uri


# ---- pmsh:Actor (crm:E39_Actor) ----

def _add_actor(g: Graph, actor: dict) -> URIRef:
    identifier = actor.get("identifier")
    actor_uri = (_iri(identifier, f"identifier of actor {actor['name']!r}") if identifier
                 else BASE[f"actor/{_q(actor['name'])}"])
    g.add((actor_uri, RDF.type, CRM.E39_Actor))
    g.add((actor_uri, RDFS.label, Literal(actor["name"])))
    return actor_uri


# ---- pmsh:Activity (crm:E7_Activity): the part of an event done by one actor, typed by a task ----
MEI_TASKS = {
    "composer":    None,
    "encoder":     (WDPAGE.Q836238,  "encoding"),
    "proofreader": (WDPAGE.Q834191,  "proofreading"),
    "funder":      (WDPAGE.Q6055890, "funding"),
}


def _mei_task(role: str) -> dict:
    if role not in MEI_TASKS:
        raise ValueError(f"unknown MEI role {role!r}")
    task = MEI_TASKS[role]
    return {"name": task[1], "identifier": str(task[0])} if task else {}


def _add_contributions(g: Graph, event_uri: URIRef, actors: list[dict]) -> dict[URIRef, URIRef]:
    activities = {}
    for actor in actors:
        name = actor.get("name")
        if not name:
            continue
        actor_uri = _add_actor(g, actor)
        task_uri = _add_vocabulary_type(g, actor.get("task", {}), f"task of {name!r}")
        if not task_uri:
            g.add((event_uri, CRM.P14_carried_out_by, actor_uri))
            continue

        if task_uri not in activities:
            task_id = str(task_uri).rstrip("/").rsplit("/", 1)[-1]
            activity_uri = URIRef(f"{event_uri}/activity/{_q(task_id)}")
            if any(uri == activity_uri for uri, _, _ in activities.values()):
                raise ValueError(f"two different tasks give the same sub-activity IRI {activity_uri}")
            g.add((activity_uri, RDF.type, CRM.E7_Activity))
            g.add((activity_uri, CRM.P2_has_type, task_uri))
            g.add((event_uri, CRM.P9_consists_of, activity_uri))
            activities[task_uri] = (activity_uri, actor["task"]["name"], [])
        activity_uri, task_name, names = activities[task_uri]
        names.append(name)
        g.add((activity_uri, CRM.P14_carried_out_by, actor_uri))

    for activity_uri, task_name, names in activities.values():
        g.add((activity_uri, RDFS.label, Literal(f"{task_name} by {', '.join(names)}")))
    return {task_uri: activity_uri for task_uri, (activity_uri, _, _) in activities.items()}


# ---- pmsh:Right (crm:E30_Right) ----

def add_rights(g: Graph, fid: str, kind: str, rights: dict, file_uris: list[URIRef]) -> None:
    holder, license_text = rights.get("holder"), rights.get("license")
    if not (holder or license_text):
        return

    rights_uri = BASE[f"rights/{kind}/{_q(fid)}"]
    g.add((rights_uri, RDF.type, CRM.E30_Right))
    g.add((rights_uri, RDFS.label, Literal(license_text or f"Rights held by {holder}")))
    for file_uri in file_uris:
        g.add((file_uri, CRM.P104_is_subject_to, rights_uri))

    if holder:
        g.add((_add_actor(g, {"name": holder}), CRM.P75_possesses, rights_uri))


# ---- pmsh:Study (hdto:HC9_Study, urn:eccch), one per MEI file, media file or acquisition folder,
#      its discipline, its pmsh:Project (hdto:HC13_Project) and its team, a pmsh:Group (crm:E74_Group) ----

def add_study(g: Graph, fid: str, kind: str, title: str, team: dict) -> URIRef:
    digits = f"{uuid5(NAMESPACE_URL, BASE[f'study/{kind}/{_q(fid)}']).int % 10**16:016d}"
    study_uri = URIRef("urn:eccch:" + "-".join(re.findall(r"\d{4}", digits)))
    g.add((study_uri, RDF.type, HDTO.HC9_Study))
    g.add((study_uri, RDFS.label, Literal(f"Study of {title}")))
    g.add((study_uri, HDTO.HP24_has_disciplinary_focus, _add_vocabulary_type(g, DISCIPLINE, "DISCIPLINE")))

    project_uri = BASE[f"project/{_q(PROJECT)}"]
    g.add((project_uri, RDF.type, HDTO.HC13_Project))
    g.add((project_uri, RDFS.label, Literal(PROJECT)))
    g.add((study_uri, CRM.P17_was_motivated_by, project_uri))

    if _is_filled(team):
        if not team.get("name"):
            raise ValueError("the team of the study is filled in but its name is missing")
        team_uri = _add_actor(g, team)
        g.add((team_uri, RDF.type, CRM.E74_Group))
        g.add((study_uri, CRM.P14_carried_out_by, team_uri))
        g.add((project_uri, CRM.P11_had_participant, team_uri))
    return study_uri



# ---- HP26 from the pmsh:Study to an event and to the pmsh:Actor who carried it out ----

def add_studied_event(g: Graph, study_uri: URIRef, event_uri: URIRef) -> None:
    g.add((study_uri, HDTO.HP26_studied_specifically, event_uri))
    for actor_uri in list(g.objects(event_uri, CRM.P14_carried_out_by)):
        g.add((study_uri, HDTO.HP26_studied_specifically, actor_uri))


# =============================================================================
# Shapes of the MEI chain
# =============================================================================

# ---- pmsh:NotatedMusic (lrm:F2_Expression, P2 wd:Q109274999) ----

def add_notated_music(g: Graph, fid: str, title: str, work_url: str | None) -> URIRef:
    local_uri = BASE[f"expression/score/{_q(fid)}"]
    notated_music_uri = _iri(work_url, "work URL") if work_url else local_uri

    g.add((notated_music_uri, RDF.type, LRM.F2_Expression))
    g.add((notated_music_uri, RDF.type, HDTO.HC4_Intangible_Heritage_Entity))
    _add_type(g, WDPAGE.Q109274999, "notated music")
    g.add((notated_music_uri, CRM.P2_has_type, WDPAGE.Q109274999))
    g.add((notated_music_uri, RDFS.label, Literal(f"{title} (notated music)")))
    _add_title(g, notated_music_uri, title, URIRef(f"{local_uri}#title"))
    return notated_music_uri


# ---- pmsh:Composing (lrm:F28_Expression_Creation, P2 wd:Q11895763) ----

def add_composing(g: Graph, fid: str, meta: dict, notated_music_uri: URIRef) -> URIRef:
    composing_uri = BASE[f"expression_creation/score/{_q(fid)}"]

    g.add((composing_uri, RDF.type, LRM.F28_Expression_Creation))
    _add_type(g, WDPAGE.Q11895763, "music composing")
    g.add((composing_uri, CRM.P2_has_type, WDPAGE.Q11895763))
    g.add((composing_uri, RDFS.label, Literal(f"Composing of {meta['title']}")))
    g.add((composing_uri, LRM.R17_created, notated_music_uri))

    creation_date = meta["creation_date"]
    not_before, not_after = creation_date["date_notbefore"], creation_date["date_notafter"]
    if not_before or not_after:
        begin = _date_bounds(not_before)[0] if not_before else None
        end = _date_bounds(not_after)[1] if not_after else None
        label = creation_date["date_text"] or "/".join(value for value in (not_before, not_after) if value)
        _add_time_span(g, composing_uri, begin, end, label)

    location = meta["creation_location"]
    place_uri = _add_place(g, {"name": location["settlement"] or location["country"],
                               "geonames": _normalize_geonames(location["settlement_uri"])})
    if place_uri:
        g.add((composing_uri, CRM.P7_took_place_at, place_uri))

    composers = {}
    for composer in meta["composer"]:
        name = composer["name"]
        if name and not composers.get(name, {}).get("auth_uri"):
            composers[name] = composer
    _add_contributions(g, composing_uri, [
        {"name": name, "identifier": composer["auth_uri"], "task": _mei_task("composer")}
        for name, composer in composers.items()
    ])
    return composing_uri


# ---- pmsh:MEIcontent (lrm:F3_Manifestation, P2 wd:Q6941507) ----

def add_mei_content(g: Graph, fid: str, title: str, notated_music_uri: URIRef) -> URIRef:
    mei_content_uri = BASE[f"manifestation/mei/{_q(fid)}"]

    g.add((mei_content_uri, RDF.type, LRM.F3_Manifestation))
    _add_type(g, WDPAGE.Q6941507, "Music Encoding Initiative")
    g.add((mei_content_uri, CRM.P2_has_type, WDPAGE.Q6941507))
    g.add((mei_content_uri, RDFS.label, Literal(f"{title} (MEI content)")))
    _add_title(g, mei_content_uri, title)

    g.add((mei_content_uri, LRM.R4_embodies, notated_music_uri))
    return mei_content_uri


# ---- pmsh:MEIfile (lrm:F5_Item + crmdig:D1_Digital_Object, P2 wd:Q6941507) ----

def add_mei_file(g: Graph, fid: str, title: str, mei_content_uri: URIRef) -> URIRef:
    mei_file_uri = BASE[f"item/mei/{_q(fid)}"]

    g.add((mei_file_uri, RDF.type, LRM.F5_Item))
    g.add((mei_file_uri, RDF.type, CRMdig.D1_Digital_Object))
    g.add((mei_file_uri, RDF.type, HDTO.HC5_Digital_Representation))
    _add_type(g, WDPAGE.Q6941507, "Music Encoding Initiative")
    g.add((mei_file_uri, CRM.P2_has_type, WDPAGE.Q6941507))
    g.add((mei_file_uri, RDFS.label, Literal(f"{title} (MEI file)")))
    _add_title(g, mei_file_uri, title)

    g.add((mei_file_uri, LRM.R7_exemplifies, mei_content_uri))
    return mei_file_uri


# ---- pmsh:Editing (lrm:F30_Manifestation_Creation), of the MEI content or of the source ----

def add_editing(g: Graph, fid: str, kind: str, edition_uri: URIRef, notated_music_uri: URIRef) -> URIRef:
    editing_uri = BASE[f"manifestation_creation/{kind}/{_q(fid)}"]

    g.add((editing_uri, RDF.type, LRM.F30_Manifestation_Creation))
    g.add((editing_uri, RDFS.label, Literal(f"Editing of {g.value(edition_uri, RDFS.label)}")))
    g.add((editing_uri, LRM.R24_created, edition_uri))
    g.add((editing_uri, CRM.P16_used_specific_object, notated_music_uri))
    return editing_uri


# ---- pmsh:Activity of the MEI edition: encoders, proofreaders, funders ----

def add_mei_contributors(g: Graph, meta: dict, editing_uri: URIRef) -> URIRef | None:
    persons = [{"name": person["name"], "identifier": person["orcid"], "task": _mei_task(person["role"])}
               for person in meta["mei_contributors"]]
    funders = [{"name": funder["name"], "identifier": funder["auth_uri"], "task": _mei_task("funder")}
               for funder in meta["corp_name"]["funders"]]
    activities = _add_contributions(g, editing_uri, persons + funders)
    return activities.get(MEI_TASKS["encoder"][0])


# ---- P16 from the encoding to the pmsh:Book that was encoded, as in the draw.io model ----

def add_encoded_copy(g: Graph, encoding_uri: URIRef | None, book_uri: URIRef | None) -> None:
    if encoding_uri and book_uri:
        g.add((encoding_uri, CRM.P16_used_specific_object, book_uri))


# ---- pmsh:EditedMusicSheet (lrm:F3_Manifestation, P2 wd:Q187947) ----

def add_edited_music_sheet(g: Graph, fid: str, title: str, rism: str | None,
                           notated_music_uri: URIRef) -> URIRef:
    local_uri = BASE[f"manifestation/score/{_q(fid)}"]
    edited_music_sheet_uri = _iri(rism, "RISM identifier of the source") if rism else local_uri

    g.add((edited_music_sheet_uri, RDF.type, LRM.F3_Manifestation))
    g.add((edited_music_sheet_uri, RDF.type, HDTO.HC4_Intangible_Heritage_Entity))
    _add_type(g, WDPAGE.Q187947, "sheet music")
    g.add((edited_music_sheet_uri, CRM.P2_has_type, WDPAGE.Q187947))
    g.add((edited_music_sheet_uri, RDFS.label, Literal(f"{title} (sheet music)")))
    _add_title(g, edited_music_sheet_uri, title, URIRef(f"{local_uri}#title"))

    g.add((edited_music_sheet_uri, LRM.R4_embodies, notated_music_uri))
    return edited_music_sheet_uri


# ---- pmsh:Book (lrm:F5_Item, P2 wd:Q53731850) ----

def add_book(g: Graph, fid: str, title: str, meta: dict, edited_music_sheet_uri: URIRef) -> URIRef:
    book_uri = BASE[f"item/score/{_q(fid)}"]

    g.add((book_uri, RDF.type, LRM.F5_Item))
    _add_type(g, WDPAGE.Q53731850, "individual copy of a book")
    g.add((book_uri, CRM.P2_has_type, WDPAGE.Q53731850))
    g.add((book_uri, RDFS.label, Literal(f"{title} (book)")))
    _add_title(g, book_uri, title)
    g.add((book_uri, LRM.R7_exemplifies, edited_music_sheet_uri))

    place_uri = _add_place(g, {"name": meta["source_loc"]})
    if place_uri:
        g.add((book_uri, CRM.P53_has_former_or_current_location, place_uri))

    locus = meta["locus"]
    folios = locus["locus_text"] or "-".join(
        value.strip() for value in (locus["folio_start"], locus["folio_end"]) if value)
    if folios:
        g.add((book_uri, CRM.P3_has_note, Literal(" ".join(part for part in (locus["label"], folios) if part))))
    return book_uri


# ---- Source of the encoding: pmsh:EditedMusicSheet, its pmsh:Editing and the pmsh:Book ----

def add_source(g: Graph, fid: str, title: str, meta: dict, notated_music_uri: URIRef,
               mei_content_uri: URIRef, mei_file_uri: URIRef, study_uri: URIRef) -> URIRef | None:
    source, repository = meta["source_desc"], meta["source_loc"]
    if not (_is_filled(source) or repository):
        return None

    source_title = source["title_source"] or title
    edited_music_sheet_uri = add_edited_music_sheet(g, fid, source_title, source["RISM"], notated_music_uri)
    g.add((edited_music_sheet_uri, LRM.R78_has_alternate, mei_content_uri))
    g.add((study_uri, HDTO.HP23_was_about, edited_music_sheet_uri))
    g.add((mei_file_uri, HDTO.HP22_represents, edited_music_sheet_uri))

    editing_uri = add_editing(g, fid, "score", edited_music_sheet_uri, notated_music_uri)
    g.add((study_uri, HDTO.HP26_studied_specifically, editing_uri))
    if source["imprint_date"]:
        _add_time_span(g, editing_uri, *_date_bounds(source["imprint_date"]), source["imprint_date"])
    place_uri = _add_place(g, {"name": source["imprint_settlement"],
                               "geonames": _normalize_geonames(source["imprint_settlement_uri"])})
    if place_uri:
        g.add((editing_uri, CRM.P7_took_place_at, place_uri))

    if repository:
        return add_book(g, fid, source_title, meta, edited_music_sheet_uri)
    return None


# ---- One MEI file ----

def build_graph(meta: dict) -> Graph:
    title = meta["title"]
    if not title:
        raise ValueError("no title found in the MEI header")
    fid = meta["file_id"]

    g = Graph()
    notated_music_uri = add_notated_music(g, fid, title, meta["work_url"])
    composing_uri = add_composing(g, fid, meta, notated_music_uri)
    mei_content_uri = add_mei_content(g, fid, title, notated_music_uri)
    editing_uri = add_editing(g, fid, "mei", mei_content_uri, notated_music_uri)
    encoding_uri = add_mei_contributors(g, meta, editing_uri)
    mei_file_uri = add_mei_file(g, fid, title, mei_content_uri)
    study_uri = add_study(g, fid, "mei", title, meta["corp_name"]["team"])
    g.add((study_uri, HDTO.HP25_has_created, mei_file_uri))
    g.add((study_uri, HDTO.HP23_was_about, notated_music_uri))
    add_studied_event(g, study_uri, composing_uri)
    g.add((mei_file_uri, HDTO.HP22_represents, notated_music_uri))
    copyright = meta["copyright"]
    add_rights(g, fid, "mei", {"holder": copyright["holder"], "license": copyright["text"]}, [mei_file_uri])
    book_uri = add_source(g, fid, title, meta, notated_music_uri, mei_content_uri, mei_file_uri, study_uri)
    add_encoded_copy(g, encoding_uri, book_uri)
    return g


# =============================================================================
# Main
# =============================================================================

if __name__ == "__main__":
    graph = Graph()
    for prefix, namespace in PREFIXES.items():
        graph.bind(prefix, namespace)

    for path in sorted(glob.glob(f"{INPUT_DIR}/*.mei")):
        try:
            graph += build_graph(extract_header(path))
        except (OSError, ValueError, etree.LxmlError) as e:
            print(f"[FAIL] {path}: {e}")
            continue
        print(f"[OK]   {path}")

    graph.serialize(destination=OUTPUT, format="turtle")
    print(f"-> {OUTPUT} ({len(graph)} triples)")
