import copy
import os
from datetime import datetime, timedelta, timezone

import mongomock
import pytest

import bf
import settings
from tracker import Tracker

HERE = os.path.dirname(__file__)

# stands in for bibframe2marc: one MARC record with the instance URI in the 001
TINY_XSL = """<?xml version="1.0"?>
<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"
    xmlns:bf="http://id.loc.gov/ontologies/bibframe/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
    xmlns:marc="http://www.loc.gov/MARC21/slim">
  <xsl:template match="/">
    <marc:record><marc:controlfield tag="001"><xsl:value-of select="//bf:Instance/@rdf:about"/></marc:controlfield></marc:record>
  </xsl:template>
</xsl:stylesheet>
"""


def rdf(instance_uri="http://id.loc.gov/resources/instances/23841762", lccn="  2023522364", eid="e1791892825846",
        extra=""):
    instance = ""
    if instance_uri is not None:
        instance = (f'<bf:Instance rdf:about="{instance_uri}"><bf:identifiedBy><bf:Lccn><rdf:value>9999</rdf:value>'
                    '<bf:status><bf:Status rdf:about="http://id.loc.gov/vocabulary/mstatus/cancinv"/></bf:status>'
                    f'</bf:Lccn></bf:identifiedBy><bf:identifiedBy><bf:Lccn><rdf:value>{lccn}</rdf:value></bf:Lccn>'
                    '</bf:identifiedBy><bf:instanceOf rdf:resource="http://id.loc.gov/resources/works/23841762"/></bf:Instance>')
    return ('<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            'xmlns:bf="http://id.loc.gov/ontologies/bibframe/" xmlns:lclocal="http://id.loc.gov/ontologies/lclocal/" '
            'xmlns:void="http://rdfs.org/ns/void#">'
            '<bf:Work rdf:about="http://id.loc.gov/resources/works/23841762"/>'
            f'{instance}<void:DatasetDescription><lclocal:eid>{eid}</lclocal:eid>'
            '<lclocal:d999>=999  ff $i 20cb79cf-62ad-55a7-a1e8-c47a9528ae22 $s c88178e2-eff8-4c8b-87c1-1eb4aaaaaaaa</lclocal:d999>'
            f'{extra}</void:DatasetDescription></rdf:RDF>')


def folio_record(hrid, updated, title="Before", generation=0):
    """A FOLIO read as folio.Folio.fetch returns it."""
    return {
        "hrid": hrid,
        "instance": {"id": "20cb79cf-62ad-55a7-a1e8-c47a9528ae22", "hrid": hrid, "_version": generation + 1,
                     "source": "MARC", "metadata": {"updatedDate": updated}},
        "sourceRecord": {
            "id": f"srs-{generation}", "generation": generation, "state": "ACTUAL",
            "metadata": {"updatedDate": updated, "updatedByUserId": "user-1"},
            "parsedRecord": {"content": {"leader": "00000nam a2200000 i 4500", "fields": [
                {"001": hrid}, {"245": {"ind1": "1", "ind2": "0", "subfields": [{"a": title}]}}]}},
        },
    }


class FakeFolio:
    def __init__(self):
        self.records = {}   # hrid -> record, None, or an Exception to raise
        self.calls = []

    def fetch(self, hrid):
        self.calls.append(hrid)
        value = self.records.get(hrid)
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value)


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 2, 15, 0, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def forward(self, **kwargs):
        self.t += timedelta(**kwargs)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def folio():
    return FakeFolio()


@pytest.fixture
def tracker(tmp_path, monkeypatch, clock, folio):
    xsl = tmp_path / "bibframe2marc_9.9.9.xsl"
    xsl.write_text(TINY_XSL)
    monkeypatch.setattr(settings, "BF2MARC_XSL", str(xsl))
    monkeypatch.setattr(settings, "SAMPLE_PERCENT", 100.0)
    monkeypatch.setattr(settings, "FOLLOWUP_MINUTES", 60.0)
    monkeypatch.setattr(settings, "FOLLOWUP_ATTEMPTS", 3)
    monkeypatch.setattr(settings, "BEFORE_ATTEMPTS", 3)
    monkeypatch.setattr(settings, "BEFORE_RETRY_SECONDS", 60.0)
    collection = mongomock.MongoClient(tz_aware=True)["bfe2"]["recordTracker"]
    data = tmp_path / "data"
    data.mkdir()
    return Tracker(collection, folio, bf.Converter(), data_dir=str(data), now=clock)
