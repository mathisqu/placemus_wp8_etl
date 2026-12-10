# Photos, 3D models and impulse responses to RDF/Turtle conversion
# Ontologies: CIDOC CRM v7.1.3 + CRMdig v5.0 + HDTO

import calendar
import glob
import json
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5

from PIL import ExifTags, Image
from pymediainfo import MediaInfo
from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, RDFS, XSD


# =============================================================================
# Configuration
# =============================================================================

Image.MAX_IMAGE_PIXELS = None

INPUT_DIRS = ["360_photos", "3d", "impulse_responses"]
OUTPUT = "output_photo_3d.ttl"
PROJECT = "PlaceMUS XR"
DISCIPLINE = {"name": "cultural heritage", "identifier": "https://www.wikidata.org/wiki/Q210272"}

CRM    = Namespace("http://www.cidoc-crm.org/cidoc-crm/")
CRMdig = Namespace("http://www.cidoc-crm.org/extensions/crmdig/")
HDTO   = Namespace("http://isl.ics.forth.gr/ontology/echoes/")
BASE   = Namespace("http://placemus.eu/")
WDPAGE = Namespace("https://www.wikidata.org/wiki/")
GEO    = Namespace("http://www.opengis.net/ont/geosparql#")
WGS84  = Namespace("http://www.w3.org/2003/01/geo/wgs84_pos#")

PREFIXES = {"crm": CRM, "crmdig": CRMdig, "hdto": HDTO, "placemus": BASE, "wdpage": WDPAGE, "geo": GEO, "wgs84": WGS84}

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"}


# =============================================================================
# Reading the input folders
# =============================================================================

# ---- Acquisition folders and their sidecar.json ----

def list_acquisition_folders() -> list[Path]:
    folders = []
    for directory in INPUT_DIRS:
        for sidecar_path in sorted(glob.glob(f"{directory}/*/sidecar.json")):
            folders.append(Path(sidecar_path).parent)
    return folders


def read_sidecar(folder: Path) -> dict:
    with open(folder / "sidecar.json", encoding="utf-8") as f:
        return json.load(f)


def detect_kind(sidecar: dict) -> str:
    if "impulse_responses" in sidecar:
        return "impulse_response"
    return "3d" if "master" in sidecar else "photo"


# ---- Photos of a folder (sidecar without a master or impulse_responses block), described by the block photos ----

def list_photos(folder: Path, sidecar: dict) -> list[Path]:
    photos = sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXTENSIONS)
    if not photos:
        raise FileNotFoundError(f"no photo found in {folder}")
    for entry in sidecar.get("photos", []):
        if entry.get("file"):
            if folder / entry["file"] not in photos:
                raise FileNotFoundError(f"photo not found: {folder / entry['file']}")
        elif _is_filled(entry):
            raise ValueError("a photo is filled in but its file is missing")
    return photos


# ---- 3D files of a folder (sidecar blocks raw, master and derived) ----

def _existing_file(folder: Path, relative_path: str, what: str) -> Path:
    path = folder / relative_path
    if not path.is_file():
        raise FileNotFoundError(f"{what} not found: {path}")
    return path


def list_model_files(folder: Path, sidecar: dict) -> dict[str, Path]:
    master_file = sidecar["master"].get("file")
    if not master_file:
        raise ValueError("master.file is missing in the sidecar")
    model_files = {master_file: _existing_file(folder, master_file, "master file")}
    for block in ("raw", "derived"):
        for entry in sidecar.get(block, []):
            if entry.get("file"):
                model_files[entry["file"]] = _existing_file(folder, entry["file"], f"{block} file")
    return model_files


# ---- Impulse responses of a folder (sidecar block impulse_responses) ----

def list_impulse_response_files(folder: Path, sidecar: dict) -> dict[str, Path]:
    files = {}
    for entry in sidecar["impulse_responses"]:
        if entry.get("file"):
            files[entry["file"]] = _existing_file(folder, entry["file"], "impulse response file")
        elif _is_filled(entry):
            raise ValueError("an impulse response is filled in but its file is missing")
    if not files:
        raise ValueError("impulse_responses has no file in the sidecar")
    return files


# ---- Photo metadata: EXIF, XMP, size in pixels and in bytes ----

def _exif_text(value) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if not isinstance(value, str):
        return None
    return " ".join(value.replace("\x00", " ").split()) or None


def _read_exif(img: Image.Image) -> dict:
    exif = img.getexif()
    tags = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
    tags.update({ExifTags.TAGS.get(k, k): v for k, v in exif.get_ifd(ExifTags.IFD.Exif).items()})
    return tags


def _read_xmp(img: Image.Image) -> dict:
    try:
        xmp = img.getxmp()
    except (SyntaxError, ValueError):
        return {}
    descriptions = xmp.get("xmpmeta", {}).get("RDF", {}).get("Description", [])
    if isinstance(descriptions, dict):
        descriptions = [descriptions]
    merged = {}
    for description in descriptions:
        if isinstance(description, dict):
            merged.update(description)
    return merged


def _extract_device(exif: dict) -> str | None:
    make, model = _exif_text(exif.get("Make")), _exif_text(exif.get("Model"))
    if make and model and model.lower().startswith(make.lower()):
        return model
    return " ".join(part for part in (make, model) if part) or None


def _extract_capture_date(exif: dict) -> datetime | None:
    raw = _exif_text(exif.get("DateTimeOriginal"))
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


def extract_photo_metadata(path: Path) -> dict:
    with Image.open(path) as img:
        exif, xmp = _read_exif(img), _read_xmp(img)
        width, height = img.size
    return {
        "file_name":    path.name,
        "device":       _extract_device(exif),
        "capture_date": _extract_capture_date(exif),
        "is_360":       xmp.get("ProjectionType") == "equirectangular",
        "file_size":    path.stat().st_size,
        "width":        width,
        "height":       height,
    }


# ---- 3D metadata: points and polygons from the PLY or GLB header, size in bytes ----

def _read_ply_counts(path: Path) -> tuple[int | None, int | None]:
    counts = {}
    with open(path, "rb") as f:
        if f.readline().strip() != b"ply":
            raise ValueError(f"{path.name} is not a valid PLY file")
        for line in f:
            words = line.split()
            if words == [b"end_header"]:
                break
            if len(words) == 3 and words[0] == b"element":
                counts[words[1]] = int(words[2])
        else:
            raise ValueError(f"the header of {path.name} has no end")
    return counts.get(b"vertex"), counts.get(b"face")


def _read_glb_counts(path: Path) -> tuple[int | None, int | None]:
    with open(path, "rb") as f:
        header = f.read(20)
        if header[:4] != b"glTF" or header[16:20] != b"JSON":
            raise ValueError(f"{path.name} is not a valid GLB file")
        gltf = json.loads(f.read(int.from_bytes(header[12:16], "little")))

    accessors = gltf.get("accessors", [])
    positions, polygons = set(), 0
    for mesh in gltf.get("meshes", []):
        for primitive in mesh["primitives"]:
            position = primitive["attributes"]["POSITION"]
            positions.add(position)
            count = accessors[primitive.get("indices", position)]["count"]
            mode = primitive.get("mode", 4)
            if mode == 4:
                polygons += count // 3
            elif mode in (5, 6):
                polygons += count - 2
    return sum(accessors[position]["count"] for position in positions), polygons


MODEL_READERS = {".ply": _read_ply_counts, ".glb": _read_glb_counts}


def extract_model_metadata(file_name: str, path: Path) -> dict:
    reader = MODEL_READERS.get(path.suffix.lower())
    points, polygons = reader(path) if reader else (None, None)
    return {
        "file_name":     file_name,
        "file_size":     path.stat().st_size,
        "point_count":   points or None,
        "polygon_count": polygons or None,
    }


# ---- Impulse response metadata: size in bytes, duration, sampling rate, bit depth and channels of the audio file ----

def _first_track(media_info: MediaInfo, track_type: str):
    return next((t for t in media_info.tracks if t.track_type == track_type), None)


def extract_impulse_response_metadata(file_name: str, path: Path) -> dict:
    audio = _first_track(MediaInfo.parse(str(path)), "Audio")
    return {
        "file_name":     file_name,
        "file_size":     path.stat().st_size,
        "duration":      audio.duration / 1000 if audio and audio.duration else None,
        "sampling_rate": audio.sampling_rate if audio else None,
        "bit_depth":     audio.bit_depth if audio else None,
        "channel_count": audio.channel_s if audio else None,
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
# Shapes of the photo, 3D and impulse response chain
# =============================================================================

# ---- Physical object (sidecar block object): pmsh:Instrument, pmsh:Building, pmsh:BuildingPart, pmsh:PhysicalFeature, pmsh:Site ----

OBJECT_CLASSES = {
    "instrument":       CRM["E22_Human-Made_Object"],
    "building":         CRM["E24_Physical_Human-Made_Thing"],
    "building_part":    CRM["E24_Physical_Human-Made_Thing"],
    "physical_feature": CRM.E26_Physical_Feature,
    "site":             CRM.E27_Site,
}

TARGET_TYPES = {
    "instrument":    (WDPAGE.Q34379, "musical instrument"),
    "building":      (WDPAGE.Q41176, "building"),
    "building_part": (WDPAGE.Q3305339, "building part"),
}

PARENT_CATEGORIES = {
    "building":         ["site"],
    "building_part":    ["building", "building_part"],
    "physical_feature": ["site", "building", "building_part", "physical_feature"],
}


# ---- pmsh:Dimension (crm:E54_Dimension) and pmsh:MeasurementUnit (crm:E58_Measurement_Unit), object.dimensions ----

def _add_object_dimension(g: Graph, object_uri: URIRef, local_uri: URIRef, dimension: dict, what: str) -> None:
    kind, value, unit = dimension.get("type", {}), dimension.get("value"), dimension.get("unit", {})
    if not kind.get("name") or value is None or not unit.get("name"):
        raise ValueError(f"a dimension of {what} needs a type, a value and a unit")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"the value of dimension {kind['name']!r} must be a number, got {value!r}")
    if not re.fullmatch(r"https://www\.wikidata\.org/wiki/Q\d+", unit.get("identifier") or ""):
        raise ValueError(f"the unit {unit['name']!r} needs a Wikidata identifier (https://www.wikidata.org/wiki/Q...)")

    type_uri = _add_vocabulary_type(g, kind, f"type of dimension {kind['name']!r}")
    unit_uri = _add_vocabulary_type(g, unit, f"unit {unit['name']!r}", CRM.E58_Measurement_Unit)
    dimension_uri = URIRef(f"{local_uri}/dimension/{_q(kind['name'])}")
    g.add((dimension_uri, RDF.type, CRM.E54_Dimension))
    g.add((dimension_uri, CRM.P2_has_type, type_uri))
    g.add((dimension_uri, CRM.P90_has_value, _decimal(value)))
    g.add((dimension_uri, CRM.P91_has_unit, unit_uri))
    g.add((dimension_uri, RDFS.label, Literal(f"{value} {unit['name']}")))
    g.add((object_uri, CRM.P43_has_dimension, dimension_uri))


# ---- pmsh:Production (crm:E12_Production), object.production ----

def _add_production(g: Graph, production: dict, object_uri: URIRef, local_uri: URIRef) -> None:
    if not _is_filled(production):
        return

    production_uri = URIRef(f"{local_uri}/production")
    g.add((production_uri, RDF.type, CRM.E12_Production))
    g.add((production_uri, RDFS.label, Literal(f"Production of {g.value(object_uri, RDFS.label)}")))
    g.add((production_uri, CRM.P108_has_produced, object_uri))
    _add_date_and_place(g, production_uri, production)
    _add_contributions(g, production_uri, production.get("actors", []))


# ---- P46 between a part and the object it belongs to, object.part_of ----

def _add_part_of(g: Graph, part_of: dict, category: str, object_uri: URIRef, what: str) -> None:
    if not _is_filled(part_of):
        return
    allowed = PARENT_CATEGORIES.get(category)
    if not allowed:
        raise ValueError(f"{what}.part_of cannot be filled in when {what}.category is {category!r}")
    if part_of.get("category") not in allowed:
        raise ValueError(f"{what}.part_of.category must be one of {allowed} for a {category}, "
                         f"got {part_of.get('category')!r}")

    parent_uri = add_object(g, part_of, f"{what}.part_of")
    g.add((parent_uri, CRM.P46_is_composed_of, object_uri))


# ---- Physical object, object ----

def add_object(g: Graph, obj: dict, what: str = "object") -> URIRef:
    category, name = obj.get("category"), obj.get("name")
    if category not in OBJECT_CLASSES:
        raise ValueError(f"{what}.category must be one of {list(OBJECT_CLASSES)}, got {category!r}")
    if not name:
        raise ValueError(f"{what}.name is missing in the sidecar")

    local_uri = BASE[f"{category}/{_q(name)}"]
    identifier = obj.get("identifier")
    object_uri = _iri(identifier, f"{what}.identifier") if identifier else local_uri
    g.add((object_uri, RDF.type, OBJECT_CLASSES[category]))
    g.add((object_uri, RDFS.label, Literal(name)))

    type_uri = _add_vocabulary_type(g, obj.get("type", {}), f"{what}.type")
    if not type_uri:
        raise ValueError(f"{what}.type is missing in the sidecar")
    use = obj.get("use", {})
    if category in ("instrument", "site") and _is_filled(use):
        raise ValueError(f"{what}.use cannot be filled in when {what}.category is {category!r}")

    if category in TARGET_TYPES:
        target_type_uri, target_type_label = TARGET_TYPES[category]
        _add_type(g, target_type_uri, target_type_label)
        g.add((object_uri, CRM.P2_has_type, target_type_uri))

    if category == "instrument":
        g.add((object_uri, CRM.P101_had_as_general_use, type_uri))
    else:
        g.add((object_uri, CRM.P2_has_type, type_uri))
        use_uri = _add_vocabulary_type(g, use, f"{what}.use")
        if use_uri:
            g.add((object_uri, CRM.P101_had_as_general_use, use_uri))

    place_uri = _add_place(g, obj.get("location", {}))
    if place_uri:
        g.add((object_uri, CRM.P53_has_former_or_current_location, place_uri))

    if obj.get("inventory_number"):
        _add_identifier(g, object_uri, obj["inventory_number"], URIRef(f"{local_uri}#identifier"))
    if obj.get("note"):
        g.add((object_uri, CRM.P3_has_note, Literal(obj["note"])))

    materials = [material for material in obj.get("materials", []) if _is_filled(material)]
    dimensions = [dimension for dimension in obj.get("dimensions", []) if _is_filled(dimension)]
    if category == "site" and (materials or dimensions):
        raise ValueError(f"{what}.materials and {what}.dimensions cannot be filled in "
                         f"when {what}.category is 'site'")
    for material in materials:
        material_uri = _add_vocabulary_type(g, material, f"{what}.materials", CRM.E57_Material)
        g.add((object_uri, CRM.P45_consists_of, material_uri))
    for dimension in dimensions:
        _add_object_dimension(g, object_uri, local_uri, dimension, what)

    _add_production(g, obj.get("production", {}), object_uri, local_uri)
    _add_part_of(g, obj.get("part_of", {}), category, object_uri, what)
    return object_uri


# ---- pmsh:Digitization (crmdig:D2_Digitization_Process), acquisition ----

def add_digitization(g: Graph, fid: str, kind: str, acquisition: dict, object_uri: URIRef) -> URIRef:
    digitization_uri = BASE[f"digitization/{kind}/{_q(fid)}"]

    g.add((digitization_uri, RDF.type, CRMdig.D2_Digitization_Process))
    g.add((digitization_uri, RDFS.label, Literal(f"Digitization of {g.value(object_uri, RDFS.label)}")))
    g.add((digitization_uri, CRMdig.L1_digitized, object_uri))
    _add_digitization_details(g, digitization_uri, acquisition, "acquisition")
    return digitization_uri


# ---- pmsh:Digitization from the EXIF of the photos: pmsh:TimeSpan and pmsh:Equipment left empty by the sidecar ----

def add_exif_capture(g: Graph, digitization_uri: URIRef, acquisition: dict, photos: list[dict]) -> None:
    if not acquisition.get("date"):
        dates = sorted(photo["capture_date"] for photo in photos if photo["capture_date"])
        if dates:
            first, last = dates[0], dates[-1]
            label = first.isoformat() if first == last else f"{first.isoformat()}/{last.isoformat()}"
            _add_time_span(g, digitization_uri, Literal(first), Literal(last), label)

    if not any(equipment.get("name") for equipment in acquisition.get("equipment", [])):
        for device in sorted({photo["device"] for photo in photos if photo["device"]}):
            camera_type = {"name": "digital camera", "identifier": str(WDPAGE.Q62927)}
            _add_equipment(g, digitization_uri, {"name": device, "type": camera_type})


# ---- pmsh:Dimension (crm:E54_Dimension) and pmsh:MeasurementUnit of a file, from the file itself ----

FILE_DIMENSIONS = [
    ("file_size",     WDPAGE.Q1146367,            "file size",     WDPAGE.Q8799,   "byte (B)",   "B"),
    ("width",         WDPAGE.Q35059,              "width",         WDPAGE.Q355198, "pixel (px)", "px"),
    ("height",        WDPAGE.Q208826,             "height",        WDPAGE.Q355198, "pixel (px)", "px"),
    ("point_count",   BASE["type/point_count"],   "point count",   WDPAGE.Q44946,  "point",      "points"),
    ("polygon_count", BASE["type/polygon_count"], "polygon count", WDPAGE.Q37555,  "polygon",    "polygons"),
    ("duration",      WDPAGE.Q2199864,            "duration",      WDPAGE.Q11574,  "second (s)", "s"),
    ("sampling_rate", WDPAGE.Q333746,             "sampling rate", WDPAGE.Q39369,  "hertz (Hz)", "Hz"),
    ("bit_depth",     WDPAGE.Q1431161,            "audio bit depth", WDPAGE.Q8805, "bit (bit)",  "bit"),
    ("channel_count", BASE["type/channel_count"], "channel count", WDPAGE.Q2442307, "audio channel", "channels"),
]


def add_file_dimensions(g: Graph, fid: str, metadata: dict, file_uri: URIRef) -> None:
    for key, type_uri, type_label, unit_uri, unit_label, symbol in FILE_DIMENSIONS:
        value = metadata.get(key)
        if value is None:
            continue

        dimension_uri = BASE[f"dimension/{key}/{_q(fid)}/{_q(metadata['file_name'])}"]
        _add_type(g, type_uri, type_label)
        g.add((unit_uri, RDF.type, CRM.E58_Measurement_Unit))
        g.add((unit_uri, RDFS.label, Literal(unit_label)))

        g.add((dimension_uri, RDF.type, CRM.E54_Dimension))
        g.add((dimension_uri, CRM.P2_has_type, type_uri))
        g.add((dimension_uri, CRM.P90_has_value, _decimal(value)))
        g.add((dimension_uri, CRM.P91_has_unit, unit_uri))
        g.add((dimension_uri, RDFS.label, Literal(f"{value} {symbol}")))
        g.add((file_uri, CRM.P43_has_dimension, dimension_uri))


# ---- pmsh:Photo (crmdig:D1_Digital_Object, P2 wd:Q11856115), photos ----

def add_photo(g: Graph, fid: str, photo: dict, entry: dict, digitization_uri: URIRef, study_uri: URIRef) -> URIRef:
    photo_uri = BASE[f"photo/{_q(fid)}/{_q(photo['file_name'])}"]

    g.add((photo_uri, RDF.type, CRMdig.D1_Digital_Object))
    g.add((photo_uri, RDF.type, HDTO.HC7_Digital_Audiovisual_Object))
    g.add((study_uri, HDTO.HP25_has_created, photo_uri))
    _add_type(g, WDPAGE.Q11856115, "digital photograph")
    g.add((photo_uri, CRM.P2_has_type, WDPAGE.Q11856115))
    if photo["is_360"]:
        _add_type(g, WDPAGE.Q7370283, "360 photography")
        g.add((photo_uri, CRM.P2_has_type, WDPAGE.Q7370283))
    label = f"{entry['title']} (photo)" if entry.get("title") else photo["file_name"]
    g.add((photo_uri, RDFS.label, Literal(label)))

    add_file_dimensions(g, fid, photo, photo_uri)
    g.add((digitization_uri, CRMdig.L11_had_output, photo_uri))
    return photo_uri


# ---- pmsh:ImpulseResponse (crmdig:D9_Data_Object, P2 wd:Q1139726), impulse_responses ----

def add_impulse_response(g: Graph, fid: str, entry: dict, metadata: dict, digitization_uri: URIRef,
                         study_uri: URIRef) -> URIRef:
    title = entry.get("title")
    if not title:
        raise ValueError(f"the title of impulse response {entry['file']!r} is missing in the sidecar")

    identifier = entry.get("identifier")
    impulse_response_uri = (_iri(identifier, f"identifier of impulse response {title!r}") if identifier
                            else BASE[f"impulse_response/{_q(fid)}/{_q(entry['file'])}"])

    g.add((impulse_response_uri, RDF.type, CRMdig.D9_Data_Object))
    g.add((impulse_response_uri, RDF.type, HDTO.HC5_Digital_Representation))
    g.add((study_uri, HDTO.HP25_has_created, impulse_response_uri))
    _add_type(g, WDPAGE.Q1139726, "impulse response")
    g.add((impulse_response_uri, CRM.P2_has_type, WDPAGE.Q1139726))
    g.add((impulse_response_uri, RDFS.label, Literal(f"{title} (impulse response)")))
    for key, prefix in (("source_position", "Source position: "), ("receiver_position", "Receiver position: "),
                        ("note", "")):
        if entry.get(key):
            g.add((impulse_response_uri, CRM.P3_has_note, Literal(f"{prefix}{entry[key]}")))

    add_file_dimensions(g, fid, metadata, impulse_response_uri)
    g.add((digitization_uri, CRMdig.L11_had_output, impulse_response_uri))
    return impulse_response_uri


# ---- pmsh:3Dmodel (crmdig:D1_Digital_Object, P2 wd:Q3859833), master ----

def add_master(g: Graph, fid: str, master: dict, digitization_uri: URIRef, study_uri: URIRef) -> URIRef:
    title = master.get("title")
    if not title:
        raise ValueError("master.title is missing in the sidecar")

    identifier = master.get("identifier")
    master_uri = (_iri(identifier, "master.identifier") if identifier
                  else BASE[f"3d_model/{_q(fid)}/{_q(Path(master['file']).name)}"])

    g.add((master_uri, RDF.type, CRMdig.D1_Digital_Object))
    g.add((master_uri, RDF.type, HDTO.HC8_3D_Model))
    g.add((study_uri, HDTO.HP25_has_created, master_uri))
    _add_type(g, WDPAGE.Q3859833, "3D model")
    g.add((master_uri, CRM.P2_has_type, WDPAGE.Q3859833))
    type_uri = _add_vocabulary_type(g, master.get("type", {}), "master.type")
    if type_uri:
        g.add((master_uri, CRM.P2_has_type, type_uri))
    g.add((master_uri, RDFS.label, Literal(f"{title} (3D model)")))
    if master.get("note"):
        g.add((master_uri, CRM.P3_has_note, Literal(master["note"])))

    g.add((digitization_uri, CRMdig.L11_had_output, master_uri))
    return master_uri


# ---- pmsh:RawData (crmdig:D9_Data_Object, P2 wd:Q2110223), raw ----

def add_raw_data(g: Graph, fid: str, raw: dict, digitization_uri: URIRef) -> URIRef | None:
    title = raw.get("title")
    if not title:
        if _is_filled(raw):
            raise ValueError("a raw data entry is filled in but its title is missing")
        return None

    identifier = raw.get("identifier")
    raw_uri = (_iri(identifier, f"identifier of raw data {title!r}") if identifier
               else BASE[f"raw_data/{_q(fid)}/{_q(title)}"])

    g.add((raw_uri, RDF.type, CRMdig.D9_Data_Object))
    _add_type(g, WDPAGE.Q2110223, "raw data")
    g.add((raw_uri, CRM.P2_has_type, WDPAGE.Q2110223))
    type_uri = _add_vocabulary_type(g, raw.get("type", {}), f"type of raw data {title!r}")
    if type_uri:
        g.add((raw_uri, CRM.P2_has_type, type_uri))
    g.add((raw_uri, RDFS.label, Literal(title)))
    if raw.get("note"):
        g.add((raw_uri, CRM.P3_has_note, Literal(raw["note"])))

    g.add((digitization_uri, CRMdig.L11_had_output, raw_uri))
    return raw_uri


# ---- Derived 3D model (pmsh:3Dobject), derived ----

def add_derived(g: Graph, fid: str, derived: dict, study_uri: URIRef) -> URIRef:
    title = derived.get("title")
    if not title:
        raise ValueError(f"the title of derived model {derived['file']!r} is missing in the sidecar")

    identifier = derived.get("identifier")
    derived_uri = (_iri(identifier, f"identifier of derived model {title!r}") if identifier
                   else BASE[f"3d_object/{_q(fid)}/{_q(Path(derived['file']).name)}"])

    g.add((derived_uri, RDF.type, CRMdig.D1_Digital_Object))
    g.add((derived_uri, RDF.type, HDTO.HC8_3D_Model))
    g.add((study_uri, HDTO.HP25_has_created, derived_uri))
    type_uri = _add_vocabulary_type(g, derived.get("type", {}), f"type of derived model {title!r}")
    if type_uri:
        g.add((derived_uri, CRM.P2_has_type, type_uri))
    use_uri = _add_vocabulary_type(g, derived.get("use", {}), f"use of derived model {title!r}")
    if use_uri:
        g.add((derived_uri, CRM.P101_had_as_general_use, use_uri))
    g.add((derived_uri, RDFS.label, Literal(f"{title} (derived 3D model)")))
    if derived.get("note"):
        g.add((derived_uri, CRM.P3_has_note, Literal(derived["note"])))
    return derived_uri


# ---- pmsh:Processing (crmdig:D3_Formal_Derivation) and pmsh:Configuration ----

def add_processing(g: Graph, fid: str, model: dict, source_uris: list[URIRef],
                   model_uri: URIRef, *, is_master: bool = False) -> URIRef:
    processing = model.get("processing", {})
    title = model["title"]
    file_segment = _q(Path(model["file"]).name)
    processing_path = f"{_q(fid)}/{file_segment}"
    if is_master:
        processing_path = f"{_q(fid)}/master/{file_segment}"
    processing_uri = BASE[f"processing/{processing_path}"]

    g.add((processing_uri, RDF.type, CRMdig.D3_Formal_Derivation))
    g.add((processing_uri, RDFS.label, Literal(f"Processing of {g.value(model_uri, RDFS.label)}")))
    for source_uri in source_uris:
        g.add((source_uri, CRMdig.L21_used_as_derivation_source, processing_uri))
    g.add((processing_uri, CRMdig.L22_created_derivative, model_uri))

    actors = [actor for actor in processing.get("actors", []) if actor.get("name")]
    if not actors and not is_master:
        raise ValueError(f"the processing of {title!r} has no actor")
    for actor in actors:
        g.add((processing_uri, CRM.P14_carried_out_by, _add_actor(g, actor)))
    _add_contributions(g, processing_uri, actors)

    _add_date_and_place(g, processing_uri, processing)
    _add_techniques(g, processing_uri, processing.get("techniques", []), f"techniques of processing for {title!r}")
    for software in processing.get("software", []):
        _add_software(g, processing_uri, software)

    if processing.get("parameters"):
        configuration_uri = BASE[f"configuration/{processing_path}"]
        g.add((configuration_uri, RDF.type, CRMdig.D1_Digital_Object))
        _add_type(g, WDPAGE.Q7663702, "system configuration")
        g.add((configuration_uri, CRM.P2_has_type, WDPAGE.Q7663702))
        g.add((configuration_uri, RDFS.label, Literal(f"Parameters of {title}")))
        g.add((configuration_uri, CRM.P3_has_note, Literal(processing["parameters"])))
        g.add((processing_uri, CRMdig.L13_used_parameters, configuration_uri))

    report_uri = _add_named_resource(g, processing.get("report", {}), CRM.E31_Document,
                                     "document", f"processing report for {title!r}")
    if report_uri:
        g.add((report_uri, CRM.P70_documents, processing_uri))
    if processing.get("note"):
        g.add((processing_uri, CRM.P3_has_note, Literal(processing["note"])))
    return processing_uri


# ---- One acquisition folder ----

def build_graph(fid: str, kind: str, sidecar: dict, photos: list[dict], files: dict[str, dict]) -> Graph:
    acquisition = sidecar.get("acquisition", {})

    g = Graph()
    study_uri = add_study(g, fid, kind, sidecar.get("object", {}).get("name"), sidecar.get("team", {}))
    add_workflow(g, sidecar.get("workflow", {}), study_uri)
    object_uri = add_object(g, sidecar.get("object", {}))
    production_uri = g.value(predicate=CRM.P108_has_produced, object=object_uri)
    if production_uri:
        add_studied_event(g, study_uri, production_uri)
    digitization_uri = add_digitization(g, fid, kind, acquisition, object_uri)
    if kind == "photo":
        add_exif_capture(g, digitization_uri, acquisition, photos)
        entries = {entry["file"]: entry for entry in sidecar.get("photos", []) if entry.get("file")}
        file_uris = []
        for photo in photos:
            entry = entries.get(photo["file_name"], {})
            photo_uri = add_photo(g, fid, photo, entry, digitization_uri, study_uri)
            raw_uris = [uri for raw in entry.get("raw", []) if (uri := add_raw_data(g, fid, raw, digitization_uri))]
            if raw_uris or _is_filled(entry.get("processing", {})):
                add_processing(g, fid, {**entry, "title": entry.get("title") or photo["file_name"]},
                               raw_uris, photo_uri)
            file_uris.append(photo_uri)
    elif kind == "impulse_response":
        file_uris = [add_impulse_response(g, fid, entry, files[entry["file"]], digitization_uri, study_uri)
                     for entry in sidecar["impulse_responses"] if entry.get("file")]
    else:
        master = sidecar["master"]
        master_uri = add_master(g, fid, master, digitization_uri, study_uri)
        add_file_dimensions(g, fid, files[master["file"]], master_uri)
        raw_uris = []
        for raw in sidecar.get("raw", []):
            raw_uri = add_raw_data(g, fid, raw, digitization_uri)
            if raw_uri:
                raw_uris.append(raw_uri)
                if raw.get("file"):
                    add_file_dimensions(g, fid, files[raw["file"]], raw_uri)
        # In a 3D sidecar, raw lists the inputs used to produce this master.
        if raw_uris or _is_filled(master.get("processing", {})):
            add_processing(g, fid, master, raw_uris, master_uri, is_master=True)
        file_uris = [master_uri, *raw_uris]
        for derived in sidecar.get("derived", []):
            if not derived.get("file"):
                if _is_filled(derived):
                    raise ValueError("a derived model is filled in but its file is missing")
                continue
            derived_uri = add_derived(g, fid, derived, study_uri)
            add_file_dimensions(g, fid, files[derived["file"]], derived_uri)
            add_processing(g, fid, derived, [master_uri], derived_uri)
            file_uris.append(derived_uri)
    created_uris = list(g.objects(study_uri, HDTO.HP25_has_created))
    add_heritage_entity(g, object_uri, HDTO.HC3_Tangible_Heritage_Entity, study_uri, created_uris)
    add_rights(g, fid, kind, sidecar.get("rights", {}), file_uris)
    return g


# =============================================================================
# Main
# =============================================================================

if __name__ == "__main__":
    graph = Graph()
    for prefix, namespace in PREFIXES.items():
        graph.bind(prefix, namespace)

    for folder in list_acquisition_folders():
        try:
            sidecar = read_sidecar(folder)
            kind = detect_kind(sidecar)
            photos, files = [], {}
            if kind == "photo":
                photos = [extract_photo_metadata(path) for path in list_photos(folder, sidecar)]
                count = len(photos)
            elif kind == "impulse_response":
                files = {file_name: extract_impulse_response_metadata(file_name, path)
                         for file_name, path in list_impulse_response_files(folder, sidecar).items()}
                count = len(files)
            else:
                files = {file_name: extract_model_metadata(file_name, path)
                         for file_name, path in list_model_files(folder, sidecar).items()}
                count = len(files)
            graph += build_graph(folder.name, kind, sidecar, photos, files)
        except (OSError, ValueError) as e:
            print(f"[FAIL] {folder}: {e}")
            continue
        except (AttributeError, KeyError, TypeError) as e:
            print(f"[FAIL] {folder}: malformed sidecar ({type(e).__name__}: {e})")
            continue
        print(f"[OK]   {folder}: {kind}, {count} file(s)")

    graph.serialize(destination=OUTPUT, format="turtle")
    print(f"-> {OUTPUT} ({len(graph)} triples)")
