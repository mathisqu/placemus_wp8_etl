# Audio/Video to RDF/Turtle conversion
# Ontologies: CIDOC CRM v7.1.3 + LRMoo v1.0 + CRMdig v5.0 + HDTO

import calendar
import glob
import json
import mimetypes
import re
import unicodedata
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5

from pymediainfo import MediaInfo
from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, RDFS, XSD


# =============================================================================
# Configuration
# =============================================================================

INPUT_DIRS = ["sound_files", "video_files"]
OUTPUT = "output_av.ttl"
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

PREFIXES = {"crm": CRM, "lrm": LRM, "crmdig": CRMdig, "hdto": HDTO, "placemus": BASE, "wdpage": WDPAGE,
            "geo": GEO, "wgs84": WGS84}


# =============================================================================
# Reading the input files
# =============================================================================

# ---- Media files of the input folders ----

def detect_media_type(file_path: str) -> str | None:
    mime, _ = mimetypes.guess_type(file_path)
    if mime is None:
        return None
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("video/"):
        return "video"
    return None


def list_media_files() -> list[tuple[str, str]]:
    files = []
    for directory in INPUT_DIRS:
        for path in sorted(glob.glob(f"{directory}/*")):
            media_type = detect_media_type(path)
            if media_type:
                files.append((path, media_type))
    return files


# ---- Technical header of a media file (mediainfo) ----

def _first_track(media_info: MediaInfo, track_type: str):
    return next((t for t in media_info.tracks if t.track_type == track_type), None)


def _float_or_none(value) -> float | None:
    return float(value) if value not in (None, "") else None


def extract_header(file_path: str, media_type: str) -> dict:
    media_info = MediaInfo.parse(file_path)
    general = _first_track(media_info, "General")

    header = {
        "file_id":   Path(file_path).stem,
        "file_size": general.file_size,
        "duration":  general.duration / 1000 if general.duration else None,
        "bit_rate":  general.overall_bit_rate,
    }

    audio = _first_track(media_info, "Audio")
    header["format"] = general.format
    if general.format == "MPEG Audio" and audio and audio.format_profile == "Layer 3":
        header["format"] = "MP3"

    if media_type == "audio":
        header["sampling_rate"] = audio.sampling_rate if audio else None
        header["bit_depth"]     = audio.bit_depth if audio else None

    if media_type == "video":
        video = _first_track(media_info, "Video")
        header["width"]      = video.width if video else None
        header["height"]     = video.height if video else None
        header["frame_rate"] = _float_or_none(video.frame_rate) if video else None

    return header


# ---- Sidecar of a media file (<file name>.json) ----

def read_sidecar(file_path: str) -> dict:
    sidecar_path = Path(file_path).with_suffix(".json")
    if not sidecar_path.exists():
        raise FileNotFoundError(f"Sidecar not found: {sidecar_path}")
    with open(sidecar_path, encoding="utf-8") as f:
        return json.load(f)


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


# ---- pmsh:PreferredIdentifier (crm:E42_Identifier) ----

def _add_identifier(g: Graph, subject_uri: URIRef, value: str, identifier_uri: URIRef | None = None) -> None:
    identifier_uri = identifier_uri or URIRef(f"{subject_uri}#identifier")
    g.add((identifier_uri, RDF.type, CRM.E42_Identifier))
    g.add((identifier_uri, RDFS.label, Literal(value)))
    g.add((identifier_uri, CRM.P190_has_symbolic_content, Literal(value)))
    g.add((subject_uri, CRM.P48_has_preferred_identifier, identifier_uri))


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


# ---- Date (P4, pmsh:TimeSpan) and place (P7, pmsh:Place) of an event ----

def _add_date_and_place(g: Graph, event_uri: URIRef, block: dict) -> URIRef | None:
    if block.get("date"):
        _add_time_span(g, event_uri, *_date_bounds(block["date"]), block["date"])
    place_uri = _add_place(g, block.get("place", {}))
    if place_uri:
        g.add((event_uri, CRM.P7_took_place_at, place_uri))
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


# ---- pmsh:Procedure (crm:E29_Design_or_Procedure) and pmsh:Document (crm:E31_Document) ----

def _add_named_resource(g: Graph, value: dict, class_uri: URIRef, segment: str, what: str) -> URIRef | None:
    name = value.get("name")
    if not name:
        if _is_filled(value):
            raise ValueError(f"{what} is filled in but its name is missing")
        return None
    identifier = value.get("identifier")
    resource_uri = _iri(identifier, f"{what}.identifier") if identifier else BASE[f"{segment}/{_q(name)}"]
    g.add((resource_uri, RDF.type, class_uri))
    g.add((resource_uri, RDFS.label, Literal(name)))
    return resource_uri


# ---- Techniques (P32, pmsh:Type), pmsh:Equipment (crmdig:D8_Digital_Device), pmsh:Software (crmdig:D14_Software) ----

def _add_techniques(g: Graph, event_uri: URIRef, techniques: list[dict], what: str) -> None:
    for technique in techniques:
        technique_uri = _add_vocabulary_type(g, technique, what)
        if technique_uri:
            g.add((event_uri, CRM.P32_used_general_technique, technique_uri))


def _add_equipment(g: Graph, event_uri: URIRef, equipment: dict) -> None:
    name = equipment.get("name")
    if not name:
        if _is_filled(equipment):
            raise ValueError("an equipment is filled in but its name is missing")
        return

    identifier = equipment.get("identifier")
    equipment_uri = (_iri(identifier, f"identifier of equipment {name!r}") if identifier
                     else BASE[f"equipment/{_q(name)}"])
    type_uri = _add_vocabulary_type(g, equipment.get("type", {}), f"type of equipment {name!r}")
    if not type_uri:
        raise ValueError(f"equipment {name!r} has no type")

    g.add((equipment_uri, RDF.type, CRMdig.D8_Digital_Device))
    g.add((equipment_uri, RDFS.label, Literal(name)))
    g.add((equipment_uri, CRM.P2_has_type, type_uri))
    g.add((event_uri, CRMdig.L12_happened_on_device, equipment_uri))


def _add_software(g: Graph, event_uri: URIRef, software: dict) -> None:
    name = software.get("name")
    if not name:
        if _is_filled(software):
            raise ValueError("a software is filled in but its name is missing")
        return

    label = f"{name} {software['version']}" if software.get("version") else name
    identifier = software.get("identifier")
    software_uri = (_iri(identifier, f"identifier of software {name!r}") if identifier
                    else BASE[f"software/{_q(label)}"])
    g.add((software_uri, RDF.type, CRMdig.D14_Software))
    g.add((software_uri, RDFS.label, Literal(label)))
    g.add((event_uri, CRMdig.L23_used_software_or_firmware, software_uri))


# ---- pmsh:Digitization (crmdig:D2_Digitization_Process): what the photo/3D and audio/video pipelines share ----

def _add_digitization_details(g: Graph, digitization_uri: URIRef, block: dict, what: str) -> None:
    type_uri = _add_vocabulary_type(g, block.get("type", {}), f"{what}.type")
    if type_uri:
        g.add((digitization_uri, CRM.P2_has_type, type_uri))
    _add_date_and_place(g, digitization_uri, block)
    _add_contributions(g, digitization_uri, block.get("actors", []))
    _add_techniques(g, digitization_uri, block.get("techniques", []), f"{what}.techniques")
    for equipment in block.get("equipment", []):
        _add_equipment(g, digitization_uri, equipment)
    for software in block.get("software", []):
        _add_software(g, digitization_uri, software)

    procedure_uri = _add_named_resource(g, block.get("procedure", {}), CRM.E29_Design_or_Procedure,
                                        "procedure", f"{what}.procedure")
    if procedure_uri:
        g.add((digitization_uri, CRM.P33_used_specific_technique, procedure_uri))
    report_uri = _add_named_resource(g, block.get("report", {}), CRM.E31_Document, "document", f"{what}.report")
    if report_uri:
        g.add((report_uri, CRM.P70_documents, digitization_uri))
    if block.get("note"):
        g.add((digitization_uri, CRM.P3_has_note, Literal(block["note"])))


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


# ---- pmsh:TangibleHeritage (hdto:HC3) or pmsh:IntangibleHeritage (hdto:HC4), with HP23 and HP22 ----

def add_heritage_entity(g: Graph, entity_uri: URIRef, class_uri: URIRef, study_uri: URIRef,
                        file_uris: list[URIRef]) -> None:
    g.add((entity_uri, RDF.type, class_uri))
    g.add((study_uri, HDTO.HP23_was_about, entity_uri))
    for file_uri in file_uris:
        g.add((file_uri, HDTO.HP22_represents, entity_uri))


# ---- pmsh:Procedure (crm:E29_Design_or_Procedure) followed by the pmsh:Study, workflow ----

def add_workflow(g: Graph, workflow: dict, study_uri: URIRef) -> None:
    workflow_uri = _add_named_resource(g, workflow, CRM.E29_Design_or_Procedure, "procedure", "workflow")
    if workflow_uri:
        g.add((study_uri, CRM.P33_used_specific_technique, workflow_uri))


# ---- HP26 from the pmsh:Study to an event and to the pmsh:Actor who carried it out ----

def add_studied_event(g: Graph, study_uri: URIRef, event_uri: URIRef) -> None:
    g.add((study_uri, HDTO.HP26_studied_specifically, event_uri))
    for actor_uri in list(g.objects(event_uri, CRM.P14_carried_out_by)):
        g.add((study_uri, HDTO.HP26_studied_specifically, actor_uri))


# =============================================================================
# Shapes of the audio/video chain
# =============================================================================

# ---- pmsh:Building (crm:E24, P2 wd:Q41176) and pmsh:Instrument (crm:E22, P2 wd:Q34379), with the IRIs of the photo/3D pipeline ----

def _object_uri(value: dict, category: str, what: str) -> URIRef:
    identifier = value.get("identifier")
    return _iri(identifier, f"identifier of {what}") if identifier else BASE[f"{category}/{_q(value['name'])}"]


def _add_building(g: Graph, building: dict, what: str) -> URIRef:
    type_uri = _add_vocabulary_type(g, building.get("type", {}), f"type of {what}")
    if not type_uri:
        raise ValueError(f"{what} has no type")

    building_uri = _object_uri(building, "building", what)
    g.add((building_uri, RDF.type, CRM["E24_Physical_Human-Made_Thing"]))
    g.add((building_uri, RDFS.label, Literal(building["name"])))
    _add_type(g, WDPAGE.Q41176, "building")
    g.add((building_uri, CRM.P2_has_type, WDPAGE.Q41176))
    g.add((building_uri, CRM.P2_has_type, type_uri))
    use_uri = _add_vocabulary_type(g, building.get("use", {}), f"use of {what}")
    if use_uri:
        g.add((building_uri, CRM.P101_had_as_general_use, use_uri))
    return building_uri


def _add_instrument(g: Graph, instrument_uri: URIRef, label: str, kind: dict, what: str) -> URIRef:
    kind_uri = _add_vocabulary_type(g, kind, f"type of {what}")
    if not kind_uri:
        raise ValueError(f"{what} has no type")

    g.add((instrument_uri, RDF.type, CRM["E22_Human-Made_Object"]))
    g.add((instrument_uri, RDFS.label, Literal(label)))
    _add_type(g, WDPAGE.Q34379, "musical instrument")
    g.add((instrument_uri, CRM.P2_has_type, WDPAGE.Q34379))
    g.add((instrument_uri, CRM.P101_had_as_general_use, kind_uri))
    return instrument_uri


# ---- Date and place of an event, with the pmsh:Building standing at the place (place.type and place.use) ----

def _add_date_and_venue(g: Graph, event_uri: URIRef, block: dict) -> None:
    place_uri = _add_date_and_place(g, event_uri, block)
    if not place_uri:
        return
    place = block["place"]
    if _is_filled(place.get("type", {})):
        building = {"name": place["name"], "type": place["type"], "use": place.get("use", {})}
        building_uri = _add_building(g, building, f"place {place['name']!r}")
        g.add((building_uri, CRM.P53_has_former_or_current_location, place_uri))
    elif _is_filled(place.get("use", {})):
        raise ValueError(f"place {place['name']!r} has a use but no type")


# ---- pmsh:AudioFile / pmsh:VideoFile (lrm:F5_Item + crmdig:D1_Digital_Object, P2 wd:Q26987229 / wd:Q98405806) ----

FILE_TYPES = {
    "audio": (WDPAGE.Q26987229, "audio file"),
    "video": (WDPAGE.Q98405806, "video file"),
}


def add_file(g: Graph, fid: str, title: str, media_type: str, identifier: str | None,
             study_uri: URIRef) -> URIRef:
    file_uri = BASE[f"item/{media_type}/{_q(fid)}"]
    type_uri, type_label = FILE_TYPES[media_type]

    g.add((file_uri, RDF.type, LRM.F5_Item))
    g.add((file_uri, RDF.type, CRMdig.D1_Digital_Object))
    g.add((file_uri, RDF.type, HDTO.HC7_Digital_Audiovisual_Object))
    g.add((study_uri, HDTO.HP25_has_created, file_uri))
    _add_type(g, type_uri, type_label)
    g.add((file_uri, CRM.P2_has_type, type_uri))
    g.add((file_uri, RDFS.label, Literal(f"{title} ({type_label})")))
    _add_title(g, file_uri, title)
    if identifier:
        _add_identifier(g, file_uri, identifier)
    return file_uri


# ---- Format of the file (P2 of the pmsh:AudioFile / pmsh:VideoFile), from its technical header ----

FILE_FORMATS = {
    "MP3":    (WDPAGE.Q42591,     "MP3"),
    "Wave":   (WDPAGE.Q217570,    "Waveform Audio File Format"),
    "FLAC":   (WDPAGE.Q131481410, "Free Lossless Audio Codec"),
    "MPEG-4": (WDPAGE.Q336316,    "MPEG-4 Part 14"),
}


def add_file_format(g: Graph, header: dict, file_uri: URIRef) -> None:
    file_format = FILE_FORMATS.get(header.get("format"))
    if file_format:
        _add_type(g, *file_format)
        g.add((file_uri, CRM.P2_has_type, file_format[0]))


# ---- pmsh:Dimension (crm:E54_Dimension) and pmsh:MeasurementUnit of the file, from its technical header ----

DIMENSIONS = [
    ("file_size",     WDPAGE.Q1146367, "file size",       WDPAGE.Q8799,      "byte",              "B"),
    ("duration",      WDPAGE.Q2199864, "duration",        WDPAGE.Q11574,     "second",            "s"),
    ("bit_rate",      WDPAGE.Q194158,  "bit rate",        WDPAGE.Q549389,    "bit per second",    "bit/s"),
    ("sampling_rate", WDPAGE.Q333746,  "sampling rate",   WDPAGE.Q39369,     "hertz",             "Hz"),
    ("bit_depth",     WDPAGE.Q1431161, "audio bit depth", WDPAGE.Q8805,      "bit",               "bit"),
    ("width",         WDPAGE.Q35059,   "width",           WDPAGE.Q355198,    "pixel",             "px"),
    ("height",        WDPAGE.Q208826,  "height",          WDPAGE.Q355198,    "pixel",             "px"),
    ("frame_rate",    WDPAGE.Q119565,  "frame rate",      WDPAGE.Q136039973, "frames per second", "fps"),
]


def add_dimensions(g: Graph, header: dict, file_uri: URIRef) -> None:
    for key, type_uri, type_label, unit_uri, unit_name, symbol in DIMENSIONS:
        value = header.get(key)
        if value is None:
            continue

        dimension_uri = BASE[f"dimension/{key}/{_q(header['file_id'])}"]
        _add_type(g, type_uri, type_label)
        g.add((unit_uri, RDF.type, CRM.E58_Measurement_Unit))
        g.add((unit_uri, RDFS.label, Literal(f"{unit_name} ({symbol})")))

        g.add((dimension_uri, RDF.type, CRM.E54_Dimension))
        g.add((dimension_uri, CRM.P2_has_type, type_uri))
        g.add((dimension_uri, CRM.P90_has_value, _decimal(value)))
        g.add((dimension_uri, CRM.P91_has_unit, unit_uri))
        g.add((dimension_uri, RDFS.label, Literal(f"{value} {symbol}")))
        g.add((file_uri, CRM.P43_has_dimension, dimension_uri))


# ---- pmsh:EditedRecording (lrm:F3_Manifestation, P2 wd:Q13557414), recording.edition ----

def add_edited_recording(g: Graph, fid: str, title: str, media_type: str, file_uri: URIRef) -> URIRef:
    edited_recording_uri = BASE[f"manifestation/{media_type}/{_q(fid)}"]

    g.add((edited_recording_uri, RDF.type, LRM.F3_Manifestation))
    _add_type(g, WDPAGE.Q13557414, "recording")
    g.add((edited_recording_uri, CRM.P2_has_type, WDPAGE.Q13557414))
    g.add((edited_recording_uri, RDFS.label, Literal(f"{title} (edited recording)")))
    _add_title(g, edited_recording_uri, title)

    g.add((file_uri, LRM.R7_exemplifies, edited_recording_uri))
    return edited_recording_uri


# ---- pmsh:AudioArchive / pmsh:VideoArchive (F5_Item + E22, P2 wd:Q354004 / wd:Q5863732), digitization.carrier ----

CARRIER_TYPES = {
    "audio": (WDPAGE.Q354004,  "audio storage device"),
    "video": (WDPAGE.Q5863732, "video storage format"),
}


def add_carrier(g: Graph, fid: str, media_type: str, carrier: dict, edited_recording_uri: URIRef) -> URIRef:
    name = carrier.get("name")
    if not name:
        raise ValueError("digitization.carrier.name is missing in the sidecar")

    local_uri = BASE[f"item/{media_type}_carrier/{_q(fid)}"]
    identifier = carrier.get("identifier")
    carrier_uri = _iri(identifier, "digitization.carrier.identifier") if identifier else local_uri
    type_uri, type_label = CARRIER_TYPES[media_type]

    g.add((carrier_uri, RDF.type, LRM.F5_Item))
    g.add((carrier_uri, RDF.type, CRM["E22_Human-Made_Object"]))
    _add_type(g, type_uri, type_label)
    g.add((carrier_uri, CRM.P2_has_type, type_uri))
    g.add((carrier_uri, RDFS.label, Literal(name)))
    _add_title(g, carrier_uri, name, URIRef(f"{local_uri}#title"))

    medium_uri = _add_vocabulary_type(g, carrier.get("medium", {}), "digitization.carrier.medium")
    if medium_uri:
        g.add((carrier_uri, CRM.P101_had_as_general_use, medium_uri))
    if carrier.get("inventory_number"):
        _add_identifier(g, carrier_uri, carrier["inventory_number"], URIRef(f"{local_uri}#identifier"))
    place_uri = _add_place(g, carrier.get("location", {}))
    if place_uri:
        g.add((carrier_uri, CRM.P53_has_former_or_current_location, place_uri))

    add_rights(g, fid, f"{media_type}_carrier", carrier.get("rights", {}), [carrier_uri])

    g.add((carrier_uri, LRM.R7_exemplifies, edited_recording_uri))
    return carrier_uri


# ---- pmsh:Digitization (crmdig:D2_Digitization_Process) of the carrier into the file, digitization ----

def add_digitization(g: Graph, fid: str, media_type: str, digitization: dict, file_uri: URIRef,
                     edited_recording_uri: URIRef) -> URIRef:
    carrier_uri = add_carrier(g, fid, media_type, digitization.get("carrier", {}), edited_recording_uri)
    digitization_uri = BASE[f"digitization/{media_type}/{_q(fid)}"]

    g.add((digitization_uri, RDF.type, CRMdig.D2_Digitization_Process))
    g.add((digitization_uri, RDFS.label, Literal(f"Digitization of {g.value(carrier_uri, RDFS.label)}")))
    g.add((digitization_uri, CRMdig.L1_digitized, carrier_uri))
    g.add((digitization_uri, CRMdig.L11_had_output, file_uri))
    _add_digitization_details(g, digitization_uri, digitization, "digitization")
    return digitization_uri


# ---- pmsh:Editing (lrm:F30_Manifestation_Creation), recording.edition and score.edition ----

def add_editing(g: Graph, fid: str, kind: str, edition_uri: URIRef) -> URIRef:
    editing_uri = BASE[f"manifestation_creation/{kind}/{_q(fid)}"]

    g.add((editing_uri, RDF.type, LRM.F30_Manifestation_Creation))
    g.add((editing_uri, RDFS.label, Literal(f"Editing of {g.value(edition_uri, RDFS.label)}")))
    g.add((editing_uri, LRM.R24_created, edition_uri))
    return editing_uri


def _add_edition_details(g: Graph, edition: dict, edition_uri: URIRef, editing_uri: URIRef,
                         type_property: URIRef, what: str) -> None:
    type_uri = _add_vocabulary_type(g, edition.get("type", {}), f"{what}.type")
    if type_uri:
        g.add((edition_uri, type_property, type_uri))
    if edition.get("catalog_number"):
        _add_identifier(g, edition_uri, edition["catalog_number"])
    _add_date_and_venue(g, editing_uri, edition)
    _add_contributions(g, editing_uri, edition.get("actors", []))


# ---- pmsh:Recording (lrm:F2_Expression, P2 wd:Q3302947 / wd:Q34508), recording ----

RECORDING_TYPES = {
    "audio": (WDPAGE.Q3302947, "audio recording"),
    "video": (WDPAGE.Q34508,   "video recording"),
}

STUDIO_OR_LIVE = {
    "studio": (WDPAGE.Q15975575, "studio recording"),
    "live":   (WDPAGE.Q56123235, "live recording"),
}


def add_recording(g: Graph, fid: str, media_type: str, recording: dict,
                  edited_recording_uri: URIRef, editing_uri: URIRef) -> URIRef:
    title = recording["title"]
    identifier = recording.get("identifier")
    local_uri = BASE[f"expression/{media_type}/{_q(fid)}"]
    recording_uri = _iri(identifier, "recording.identifier") if identifier else local_uri
    type_uri, type_label = RECORDING_TYPES[media_type]

    g.add((recording_uri, RDF.type, LRM.F2_Expression))
    _add_type(g, type_uri, type_label)
    g.add((recording_uri, CRM.P2_has_type, type_uri))
    g.add((recording_uri, RDFS.label, Literal(f"{title} ({type_label})")))
    _add_title(g, recording_uri, title, URIRef(f"{local_uri}#title"))

    studio_or_live = recording.get("type")
    if studio_or_live:
        if studio_or_live not in STUDIO_OR_LIVE:
            raise ValueError(f"recording.type must be one of {list(STUDIO_OR_LIVE)}, got {studio_or_live!r}")
        type_uri, type_label = STUDIO_OR_LIVE[studio_or_live]
        _add_type(g, type_uri, type_label)
        g.add((recording_uri, CRM.P2_has_type, type_uri))

    g.add((edited_recording_uri, LRM.R4_embodies, recording_uri))
    g.add((editing_uri, CRM.P16_used_specific_object, recording_uri))
    return recording_uri


# ---- pmsh:PerformanceRecording (lrm:F28_Expression_Creation, P2 wd:Q13557414), recording ----

def add_performance_recording(g: Graph, fid: str, media_type: str, recording: dict,
                              recording_uri: URIRef) -> URIRef:
    performance_recording_uri = BASE[f"expression_creation/{media_type}/{_q(fid)}"]

    g.add((performance_recording_uri, RDF.type, LRM.F28_Expression_Creation))
    _add_type(g, WDPAGE.Q13557414, "recording")
    g.add((performance_recording_uri, CRM.P2_has_type, WDPAGE.Q13557414))
    g.add((performance_recording_uri, RDFS.label, Literal(f"Recording of {recording['title']}")))

    _add_date_and_venue(g, performance_recording_uri, recording)
    _add_contributions(g, performance_recording_uri, recording.get("actors", []))

    g.add((performance_recording_uri, LRM.R17_created, recording_uri))
    return performance_recording_uri


# ---- pmsh:PerformedMusic (lrm:F2_Expression, P2 wd:Q106805967), performance ----

def add_performed_music(g: Graph, fid: str, title: str, recording_uri: URIRef,
                        edited_recording_uri: URIRef) -> URIRef:
    performed_music_uri = BASE[f"expression/performance/{_q(fid)}"]

    g.add((performed_music_uri, RDF.type, LRM.F2_Expression))
    _add_type(g, WDPAGE.Q106805967, "performed music")
    g.add((performed_music_uri, CRM.P2_has_type, WDPAGE.Q106805967))
    g.add((performed_music_uri, RDFS.label, Literal(f"{title} (performed music)")))
    _add_title(g, performed_music_uri, title)

    g.add((recording_uri, LRM.R76_is_derivative_of, performed_music_uri))
    g.add((edited_recording_uri, LRM.R4_embodies, performed_music_uri))
    return performed_music_uri


# ---- pmsh:Performing (lrm:F28_Expression_Creation, P2 wd:Q35140), performance ----

def add_performing(g: Graph, fid: str, title: str, performance: dict, performed_music_uri: URIRef,
                   performance_recording_uri: URIRef, study_uri: URIRef) -> URIRef:
    performing_uri = BASE[f"expression_creation/performance/{_q(fid)}"]

    g.add((performing_uri, RDF.type, LRM.F28_Expression_Creation))
    g.add((study_uri, HDTO.HP26_studied_specifically, performing_uri))
    _add_type(g, WDPAGE.Q35140, "performance")
    g.add((performing_uri, CRM.P2_has_type, WDPAGE.Q35140))
    g.add((performing_uri, RDFS.label, Literal(f"Performance of {title}")))
    g.add((performing_uri, LRM.R17_created, performed_music_uri))

    _add_date_and_venue(g, performing_uri, performance)

    g.add((performance_recording_uri, LRM.R81_recorded, performing_uri))
    return performing_uri


# ---- pmsh:MusicianPerformance (lrm:F31_Performance) and the pmsh:Instrument played, performance.actors ----

def add_performer_instrument(g: Graph, fid: str, performer_name: str, instrument: dict) -> URIRef:
    what = f"the instrument of {performer_name!r}"
    name, identifier = instrument.get("name"), instrument.get("identifier")
    if identifier:
        instrument_uri = _iri(identifier, f"identifier of {what}")
    elif name:
        instrument_uri = BASE[f"instrument/{_q(name)}"]
    else:
        instrument_uri = BASE[f"instrument/{_q(fid)}/{_q(performer_name)}"]
    label = name or f"{instrument.get('type', {}).get('name')} played by {performer_name}"
    return _add_instrument(g, instrument_uri, label, instrument.get("type", {}), what)


def add_musician_performance(g: Graph, fid: str, title: str, performer: dict, performing_uri: URIRef,
                             study_uri: URIRef) -> URIRef:
    name = performer["name"]
    musician_performance_uri = BASE[f"performance/{_q(fid)}/{_q(name)}"]

    g.add((musician_performance_uri, RDF.type, LRM.F31_Performance))
    g.add((musician_performance_uri, RDFS.label, Literal(f"Performance by {name} in {title}")))
    g.add((musician_performance_uri, CRM.P14_carried_out_by, _add_actor(g, performer)))
    add_studied_event(g, study_uri, musician_performance_uri)
    g.add((musician_performance_uri, CRM.P20_had_specific_purpose, performing_uri))
    place_uri = g.value(performing_uri, CRM.P7_took_place_at)
    if place_uri:
        g.add((musician_performance_uri, CRM.P7_took_place_at, place_uri))

    instrument = performer.get("instrument", {})
    if _is_filled(instrument):
        instrument_uri = add_performer_instrument(g, fid, name, instrument)
        g.add((musician_performance_uri, CRM.P16_used_specific_object, instrument_uri))
    return musician_performance_uri


# ---- pmsh:NotatedMusic (lrm:F2_Expression, P2 wd:Q109274999), score ----

def add_notated_music(g: Graph, fid: str, title: str, identifier: str | None,
                      performed_music_uri: URIRef) -> URIRef:
    local_uri = BASE[f"expression/score/{_q(fid)}"]
    notated_music_uri = _iri(identifier, "score.identifier") if identifier else local_uri

    g.add((notated_music_uri, RDF.type, LRM.F2_Expression))
    _add_type(g, WDPAGE.Q109274999, "notated music")
    g.add((notated_music_uri, CRM.P2_has_type, WDPAGE.Q109274999))
    g.add((notated_music_uri, RDFS.label, Literal(f"{title} (notated music)")))
    _add_title(g, notated_music_uri, title, URIRef(f"{local_uri}#title"))

    g.add((performed_music_uri, LRM.R76_is_derivative_of, notated_music_uri))
    return notated_music_uri


# ---- pmsh:Composing (lrm:F28_Expression_Creation, P2 wd:Q11895763), score ----

def add_composing(g: Graph, fid: str, score: dict, notated_music_uri: URIRef, study_uri: URIRef) -> URIRef:
    composing_uri = BASE[f"expression_creation/score/{_q(fid)}"]

    g.add((composing_uri, RDF.type, LRM.F28_Expression_Creation))
    _add_type(g, WDPAGE.Q11895763, "music composing")
    g.add((composing_uri, CRM.P2_has_type, WDPAGE.Q11895763))
    g.add((composing_uri, RDFS.label, Literal(f"Composing of {score['title']}")))
    g.add((composing_uri, LRM.R17_created, notated_music_uri))

    _add_date_and_venue(g, composing_uri, score)
    _add_contributions(g, composing_uri, score.get("actors", []))
    add_studied_event(g, study_uri, composing_uri)
    return composing_uri


# ---- pmsh:EditedMusicSheet (lrm:F3_Manifestation, P2 wd:Q187947), score.edition ----

def add_edited_music_sheet(g: Graph, fid: str, title: str, notated_music_uri: URIRef) -> URIRef:
    edited_music_sheet_uri = BASE[f"manifestation/score/{_q(fid)}"]

    g.add((edited_music_sheet_uri, RDF.type, LRM.F3_Manifestation))
    _add_type(g, WDPAGE.Q187947, "sheet music")
    g.add((edited_music_sheet_uri, CRM.P2_has_type, WDPAGE.Q187947))
    g.add((edited_music_sheet_uri, RDFS.label, Literal(f"{title} (sheet music)")))
    _add_title(g, edited_music_sheet_uri, title)

    g.add((edited_music_sheet_uri, LRM.R4_embodies, notated_music_uri))
    return edited_music_sheet_uri


# ---- Score: pmsh:NotatedMusic, pmsh:Composing, pmsh:EditedMusicSheet and its pmsh:Editing, score ----

def add_score(g: Graph, fid: str, score: dict, performed_music_uri: URIRef,
              study_uri: URIRef) -> tuple[URIRef, URIRef | None]:
    notated_music_uri = add_notated_music(g, fid, score["title"], score.get("identifier"), performed_music_uri)
    add_composing(g, fid, score, notated_music_uri, study_uri)

    edition = score.get("edition", {})
    edited_music_sheet_uri = None
    if _is_filled(edition):
        edition_title = edition.get("name") or score["title"]
        edited_music_sheet_uri = add_edited_music_sheet(g, fid, edition_title, notated_music_uri)
        editing_uri = add_editing(g, fid, "score", edited_music_sheet_uri)
        g.add((editing_uri, CRM.P16_used_specific_object, notated_music_uri))
        _add_edition_details(g, edition, edited_music_sheet_uri, editing_uri, CRM.P2_has_type, "score.edition")
        add_studied_event(g, study_uri, editing_uri)
    return notated_music_uri, edited_music_sheet_uri


# ---- pmsh:Book (lrm:F5_Item, P2 wd:Q53731850), copy of the edition used by the musicians, performance.score_copy ----

def add_score_copy(g: Graph, fid: str, copy: dict, edited_music_sheet_uri: URIRef | None,
                   musician_performance_uris: list[URIRef]) -> URIRef | None:
    if not _is_filled(copy):
        return None
    name = copy.get("name")
    if not name:
        raise ValueError("performance.score_copy.name is missing in the sidecar")
    if not edited_music_sheet_uri:
        raise ValueError("performance.score_copy needs score.edition, the edition it is a copy of")

    local_uri = BASE[f"item/score/{_q(fid)}"]
    identifier = copy.get("identifier")
    book_uri = _iri(identifier, "performance.score_copy.identifier") if identifier else local_uri
    g.add((book_uri, RDF.type, LRM.F5_Item))
    _add_type(g, WDPAGE.Q53731850, "individual copy of a book")
    g.add((book_uri, CRM.P2_has_type, WDPAGE.Q53731850))
    g.add((book_uri, RDFS.label, Literal(f"{name} (book)")))
    _add_title(g, book_uri, name, URIRef(f"{local_uri}#title"))
    g.add((book_uri, LRM.R7_exemplifies, edited_music_sheet_uri))
    if copy.get("inventory_number"):
        _add_identifier(g, book_uri, copy["inventory_number"], URIRef(f"{local_uri}#identifier"))
    place_uri = _add_place(g, copy.get("location", {}))
    if place_uri:
        g.add((book_uri, CRM.P53_has_former_or_current_location, place_uri))

    for musician_performance_uri in musician_performance_uris:
        g.add((musician_performance_uri, CRM.P16_used_specific_object, book_uri))
    return book_uri


# ---- pmsh:EditedRecording and pmsh:Recording linked directly to the pmsh:NotatedMusic ----

def add_score_links(g: Graph, edited_recording_uri: URIRef, recording_uri: URIRef, notated_music_uri: URIRef) -> None:
    g.add((edited_recording_uri, LRM.R4_embodies, notated_music_uri))
    g.add((recording_uri, LRM.R76_is_derivative_of, notated_music_uri))


# ---- HP6 from the pmsh:PerformedMusic and the pmsh:NotatedMusic to each pmsh:MusicianPerformance ----

def add_manifestation_events(g: Graph, music_uri: URIRef, musician_performance_uris: list[URIRef]) -> None:
    for musician_performance_uri in musician_performance_uris:
        g.add((music_uri, HDTO.HP6_has_manifestation_event, musician_performance_uri))


# ---- pmsh:Interview (crm:E7_Activity, P2 wd:Q4202018) and its subjects, interview ----

INTERVIEW_SUBJECTS = ("building", "instrument", "reference")


def add_interview_subject(g: Graph, subject: dict) -> URIRef:
    category, name = subject.get("category"), subject.get("name")
    if category not in INTERVIEW_SUBJECTS:
        raise ValueError(f"interview.subjects.category must be one of {list(INTERVIEW_SUBJECTS)}, got {category!r}")
    if not name:
        raise ValueError("interview.subjects.name is missing in the sidecar")

    what = f"interview subject {name!r}"
    if category == "reference":
        if _is_filled(subject.get("type", {})) or _is_filled(subject.get("use", {})):
            raise ValueError(f"{what} is a reference: its type and use come from the object it points to")
        if not subject.get("identifier"):
            raise ValueError(f"{what} is a reference: interview.subjects.identifier, the IRI of the object, is missing")
        return _iri(subject["identifier"], f"{what}.identifier")
    if category == "building":
        return _add_building(g, subject, what)
    if _is_filled(subject.get("use", {})):
        raise ValueError(f"{what} is an instrument: its use cannot be filled in")
    return _add_instrument(g, _object_uri(subject, "instrument", what), name, subject.get("type", {}), what)


def add_interview(g: Graph, fid: str, media_type: str, interview: dict,
                  performance_recording_uri: URIRef, study_uri: URIRef, file_uri: URIRef) -> URIRef:
    interviewers = [actor for actor in interview.get("interviewers", []) if actor.get("name")]
    interviewees = [actor for actor in interview.get("interviewees", []) if actor.get("name")]
    subjects = [subject for subject in interview.get("subjects", []) if _is_filled(subject)]
    if not interviewers:
        raise ValueError("interview.interviewers has no interviewer with a name")
    if not interviewees:
        raise ValueError("interview.interviewees has no interviewee with a name")
    if not subjects:
        raise ValueError("interview.subjects is empty")

    interview_uri = BASE[f"interview/{media_type}/{_q(fid)}"]
    g.add((interview_uri, RDF.type, CRM.E7_Activity))
    _add_type(g, WDPAGE.Q4202018, "interview")
    g.add((interview_uri, CRM.P2_has_type, WDPAGE.Q4202018))
    type_uri = _add_vocabulary_type(g, interview.get("type", {}), "interview.type")
    if type_uri:
        g.add((interview_uri, CRM.P2_has_type, type_uri))
    names = ", ".join(actor["name"] for actor in interviewees)
    g.add((interview_uri, RDFS.label, Literal(f"Interview with {names}")))

    for actor in interviewers:
        g.add((interview_uri, CRM.P14_carried_out_by, _add_actor(g, actor)))
    for actor in interviewees:
        g.add((interview_uri, CRM.P11_had_participant, _add_actor(g, actor)))
    for subject in subjects:
        subject_uri = add_interview_subject(g, subject)
        g.add((interview_uri, CRM.P16_used_specific_object, subject_uri))
        if subject["category"] != "reference":
            add_heritage_entity(g, subject_uri, HDTO.HC3_Tangible_Heritage_Entity, study_uri, [file_uri])
    place_uri = _add_place(g, interview.get("place", {}))
    if place_uri:
        g.add((interview_uri, CRM.P7_took_place_at, place_uri))
    if interview.get("note"):
        g.add((interview_uri, CRM.P3_has_note, Literal(interview["note"])))

    g.add((interview_uri, CRM.P20_had_specific_purpose, performance_recording_uri))
    return interview_uri


# ---- One media file ----

def build_graph(header: dict, sidecar: dict, media_type: str) -> Graph:
    recording = sidecar.get("recording", {})
    title = recording.get("title")
    if not title:
        raise ValueError("recording.title is missing in the sidecar")

    performance = sidecar.get("performance", {})
    performance_title = performance.get("title") or title
    performers = [actor for actor in performance.get("actors", []) if actor.get("name")]
    interview = sidecar.get("interview", {})
    if not performers and (_is_filled(performance) or not _is_filled(interview)):
        raise ValueError("performance.actors has no performer with a name")

    fid = header["file_id"]

    g = Graph()
    study_uri = add_study(g, fid, media_type, title, sidecar.get("team", {}))
    add_workflow(g, sidecar.get("workflow", {}), study_uri)
    file_uri = add_file(g, fid, title, media_type, recording.get("file_number"), study_uri)
    add_file_format(g, header, file_uri)
    add_dimensions(g, header, file_uri)
    add_rights(g, fid, media_type, recording.get("rights", {}), [file_uri])
    recording_edition = recording.get("edition", {})
    edition_title = recording_edition.get("name") or title
    edited_recording_uri = add_edited_recording(g, fid, edition_title, media_type, file_uri)
    digitization = sidecar.get("digitization", {})
    if _is_filled(digitization):
        add_digitization(g, fid, media_type, digitization, file_uri, edited_recording_uri)
    editing_uri = add_editing(g, fid, media_type, edited_recording_uri)
    _add_edition_details(g, recording_edition, edited_recording_uri, editing_uri,
                         LRM.R69_has_physical_form, "recording.edition")
    recording_uri = add_recording(g, fid, media_type, recording, edited_recording_uri, editing_uri)
    performance_recording_uri = add_performance_recording(g, fid, media_type, recording, recording_uri)

    score = sidecar.get("score", {})
    if performers:
        add_studied_event(g, study_uri, editing_uri)
        g.add((study_uri, HDTO.HP26_studied_specifically, performance_recording_uri))
        performed_music_uri = add_performed_music(g, fid, performance_title, recording_uri, edited_recording_uri)
        performing_uri = add_performing(g, fid, performance_title, performance, performed_music_uri,
                                        performance_recording_uri, study_uri)
        musician_performance_uris = [add_musician_performance(g, fid, performance_title, performer, performing_uri,
                                                              study_uri)
                                     for performer in performers]
        add_manifestation_events(g, performed_music_uri, musician_performance_uris)
        for music_uri in (performed_music_uri, recording_uri, edited_recording_uri):
            add_heritage_entity(g, music_uri, HDTO.HC4_Intangible_Heritage_Entity, study_uri, [file_uri])

        edited_music_sheet_uri = None
        if score.get("title"):
            notated_music_uri, edited_music_sheet_uri = add_score(g, fid, score, performed_music_uri, study_uri)
            add_score_links(g, edited_recording_uri, recording_uri, notated_music_uri)
            add_manifestation_events(g, notated_music_uri, musician_performance_uris)
            add_heritage_entity(g, notated_music_uri, HDTO.HC4_Intangible_Heritage_Entity, study_uri, [file_uri])
            if edited_music_sheet_uri:
                add_heritage_entity(g, edited_music_sheet_uri, HDTO.HC4_Intangible_Heritage_Entity, study_uri, [])
        elif _is_filled(score):
            raise ValueError("score is filled in but score.title is missing")
        add_score_copy(g, fid, performance.get("score_copy", {}), edited_music_sheet_uri, musician_performance_uris)
    elif _is_filled(score):
        raise ValueError("score cannot be filled in when performance has no performer")

    if _is_filled(interview):
        add_interview(g, fid, media_type, interview, performance_recording_uri, study_uri, file_uri)
    return g


# =============================================================================
# Main
# =============================================================================

if __name__ == "__main__":
    graph = Graph()
    for prefix, namespace in PREFIXES.items():
        graph.bind(prefix, namespace)

    for path, media_type in list_media_files():
        try:
            header = extract_header(path, media_type)
            sidecar = read_sidecar(path)
            graph += build_graph(header, sidecar, media_type)
        except (FileNotFoundError, ValueError) as e:
            print(f"[FAIL] {path}: {e}")
            continue
        except (AttributeError, KeyError, TypeError) as e:
            print(f"[FAIL] {path}: malformed sidecar ({type(e).__name__}: {e})")
            continue
        print(f"[OK]   {path}")

    graph.serialize(destination=OUTPUT, format="turtle")
    print(f"-> {OUTPUT} ({len(graph)} triples)")
