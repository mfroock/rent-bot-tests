"""The owner's apartments: storage, matching a chat to an apartment, the AI's prompt, live data and the API."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from inbox import apartments as ap
from inbox.apartments import Apartments, normalize, prompt_text
from inbox.server import serve

from tests.test_inbox import Base

FULL = {"name": "Студия на Ленина", "address": "Москва, ул. Ленина, д. 17", "aliases": ["ЖК Солнечный"],
        "avito_item_ids": ["https://www.avito.ru/moskva/kvartiry/studiya_25m_4123456789?context=x"],
        "directions": "От метро Сокол 5 минут", "parking": "Во дворе", "rules": "Не курить",
        "before_notes": "Есть детская кроватка",
        "checkin": "AFTER-ключи в сейфе у двери", "wifi": "AFTER-WIFI Lenina17 / 12345678", "codes": "AFTER-CODE сейф 4821",
        "after_notes": "AFTER-NOTE счётчик в ванной", "private_notes": "SECRET-сантехник Иван"}
AFTER_PARTS = ("Инструкция по заселению: AFTER-ключи", "Wi-Fi: AFTER-WIFI", "Коды доступа: AFTER-CODE",
               "Заметки для ИИ после проверки паспорта: AFTER-NOTE")


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.apts = Apartments(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_crud_and_file(self):
        a = self.apts.create(FULL)
        self.assertTrue(a["id"])
        self.assertEqual(a["avito_item_ids"], ["4123456789"])              # the number at the end of the link
        self.assertTrue(a["active"])
        saved = json.loads((self.tmp / "apartments.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["apartments"][0]["name"], "Студия на Ленина")
        self.assertEqual(Apartments(self.tmp).find(a["id"])["wifi"], "AFTER-WIFI Lenina17 / 12345678")   # read back from disk
        b = self.apts.update(a["id"], {"wifi": "new", "aliases": "Ленина 17, ЖК Солнечный, Ленина 17", "active": False})
        self.assertEqual((b["wifi"], b["name"], b["active"]), ("new", FULL["name"], False))
        self.assertEqual(b["aliases"], ["Ленина 17", "ЖК Солнечный"])
        self.assertEqual(self.apts.set_general("  Обращайся на «вы»  "), "Обращайся на «вы»")
        self.apts.delete(a["id"])
        self.assertEqual(self.apts.all(), [])
        self.assertEqual(self.apts.general(), "Обращайся на «вы»")
        with self.assertRaises(KeyError):
            self.apts.delete(a["id"])
        with self.assertRaises(KeyError):
            self.apts.update("nope", {"name": "x"})
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["apartments.json"])   # no temp files left

    def test_validation(self):
        for bad, words in [({"name": ""}, "name"), ({"name": "x" * 201}, "too long"),
                           ({"name": "a", "checkin": "x" * 8001}, "8000"), ({"name": "a", "wifi": 5}, "text"),
                           ({"name": "a", "avito_item_ids": ["no digits"]}, "number at the end"),
                           ({"name": "a", "active": "yes"}, "true or false"), ({"name": "a", "aliases": 7}, "list")]:
            with self.assertRaises(ValueError) as cm:
                self.apts.create(bad)
            self.assertIn(words, str(cm.exception))
        self.apts.create({"name": "A", "avito_item_ids": [111]})
        with self.assertRaises(ValueError) as cm:
            self.apts.create({"name": "B", "avito_item_ids": ["111"]})
        self.assertIn("already on the apartment 'A'", str(cm.exception))
        with self.assertRaises(ValueError):
            self.apts.set_general("x" * 8001)
        with mock.patch.object(ap, "MAX_APARTMENTS", 1):
            with self.assertRaises(ValueError):
                self.apts.create({"name": "C"})

    def test_atomic_save_keeps_old_file_on_failure(self):
        self.apts.create({"name": "A"})
        before = (self.tmp / "apartments.json").read_text(encoding="utf-8")
        with mock.patch.object(ap.os, "replace", side_effect=PermissionError(13, "Access is denied")) as rep, \
                mock.patch.object(ap.time, "sleep") as sleep:
            with self.assertRaises(ap.SaveError) as cm:
                self.apts.create({"name": "B"})
        self.assertEqual(rep.call_count, ap.REPLACE_TRIES)                # retried: antivirus, OneDrive
        self.assertEqual(sleep.call_count, ap.REPLACE_TRIES - 1)
        self.assertIn("could not be saved", str(cm.exception))
        self.assertIn("Access is denied", str(cm.exception))
        self.assertEqual((self.tmp / "apartments.json").read_text(encoding="utf-8"), before)
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["apartments.json"])
        self.assertEqual([a["name"] for a in self.apts.all()], ["A"])

    def test_replace_retry_succeeds(self):
        real = os.replace
        calls = []

        def flaky(a, b):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError(13, "busy")
            return real(a, b)
        with mock.patch.object(ap.os, "replace", side_effect=flaky), mock.patch.object(ap.time, "sleep"):
            self.apts.create({"name": "A"})
        self.assertEqual(len(calls), 3)
        self.assertEqual([a["name"] for a in Apartments(self.tmp).all()], ["A"])

    def test_bad_entries_and_ids(self):
        raw = {"general": "g", "apartments": [
            {"id": "good1", "name": "Good"},
            {"id": "x1", "name": ""},                                 # no name: skipped, kept in the file
            {"id": "good1", "name": "Same id"},                       # repeated id
            {"id": "general", "name": "Reserved"},                    # reserved id
            {"name": "No id"}]}
        (self.tmp / "apartments.json").write_text(json.dumps(raw), encoding="utf-8")
        apts = self.apts.all()
        self.assertEqual([a["name"] for a in apts], ["Good", "Same id", "Reserved", "No id"])
        ids = [a["id"] for a in apts]
        self.assertEqual(len(set(ids)), 4)
        self.assertEqual(ids[0], "good1")
        self.assertNotIn("general", ids)
        self.assertEqual(ids, [a["id"] for a in Apartments(self.tmp).all()])     # stable, not random per reload
        self.assertEqual(len(self.apts.get()["warnings"]), 4)
        self.apts.update(ids[1], {"wifi": "w"})                                 # saving fixes the ids ...
        saved = json.loads((self.tmp / "apartments.json").read_text(encoding="utf-8"))["apartments"]
        self.assertEqual([a.get("id") for a in saved][:4], ids)
        self.assertIn({"id": "x1", "name": ""}, saved)                         # ... and keeps the broken one
        self.assertEqual(len(Apartments(self.tmp).get()["warnings"]), 1)

    def test_old_file_is_migrated_without_loss(self):
        old = {"general": "Старое общее", "codes_phases": ["paid"], "apartments": [
            {"id": "old1", "name": "Старая", "address": "Ленина 17", "checkin": "сейф", "wifi": "w", "parking": "p",
             "rules": "r", "ai_notes": "старые заметки", "codes": "1234", "private_notes": "мои", "active": True}]}
        (self.tmp / "apartments.json").write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        a = self.apts.find("old1")
        self.assertEqual((a["before_notes"], a["checkin"], a["codes"], a["private_notes"]), ("старые заметки", "сейф", "1234", "мои"))
        self.assertNotIn("ai_notes", a)
        self.assertEqual((self.apts.general(), self.apts.general_after()), ("Старое общее", ""))
        self.assertNotIn("codes_phases", self.apts.get())
        self.apts.update("old1", {"rules": "r2"})                              # written in the new form
        saved = json.loads((self.tmp / "apartments.json").read_text(encoding="utf-8"))
        self.assertNotIn("codes_phases", saved)
        self.assertEqual(saved["general_after"], "")
        self.assertEqual(saved["apartments"][0]["before_notes"], "старые заметки")
        self.assertNotIn("ai_notes", saved["apartments"][0])

    def test_broken_file_is_not_overwritten(self):
        (self.tmp / "apartments.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(self.apts.all(), [])
        self.assertIn("cannot be read", self.apts.error)
        with self.assertRaises(ValueError):
            self.apts.create({"name": "A"})
        self.assertEqual((self.tmp / "apartments.json").read_text(encoding="utf-8"), "{broken")

    def test_file_changed_by_hand_is_reread(self):
        self.apts.create({"name": "A"})
        data = json.loads((self.tmp / "apartments.json").read_text(encoding="utf-8"))
        data["general"] = "написано вручную, и длиннее"
        (self.tmp / "apartments.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.apts.general(), "написано вручную, и длиннее")

    def test_threads(self):
        errors = []

        def add(i):
            try:
                self.apts.create({"name": f"A{i}"})
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
        threads = [threading.Thread(target=add, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(Apartments(self.tmp).all()), 20)


class MatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.apts = Apartments(self.tmp)
        self.lenina = self.apts.create({"name": "Ленина", "address": "ул. Ленина, д. 17", "avito_item_ids": [111]})
        self.mira = self.apts.create({"name": "Мира", "address": "проспект Мира 5", "aliases": ["Мира пять"]})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_normalize(self):
        self.assertEqual(normalize("г. Москва, ул. Ленина, д. 17, кв. 5"), "ленина москва 17")
        self.assertEqual(normalize("Улица Королёва, 17 А"), "королева 17а")
        for text in ("17к2", "17 к 2", "д.17 корп.2", "17 корпус 2", "д17 к.2"):
            self.assertEqual(ap.parse_address(text)[1], "17k2", text)
        for text in ("17с1", "17 стр 1", "17 строение 1"):
            self.assertEqual(ap.parse_address(text)[1], "17s1", text)
        self.assertEqual(ap.parse_address("17/1")[1], "17-1")
        self.assertEqual(ap.parse_address("д17")[1], "17")
        self.assertEqual(ap.parse_address("ул. 8 Марта, 10"), (frozenset({"8", "марта"}), "10"))

    def test_house_must_be_exact(self):
        for other in ("Москва, ул. Ленина, 17к2", "Ленина 17/1", "Ленина 17а", "Ленина 17 стр 1", "Ленина 170"):
            self.assertIsNone(self.apts.match({"listing": {"address": other}})[0], other)
        k2 = self.apts.create({"name": "К2", "address": "ул. Ленина, д.17 корп.2"})
        self.assertEqual(self.apts.match({"listing": {"address": "Москва, Ленина, 17к2"}})[0]["id"], k2["id"])
        self.assertEqual(self.apts.match({"listing": {"address": "Москва, Ленина, 17"}})[0]["id"], self.lenina["id"])

    def test_owner_address_without_city(self):
        apts = Apartments(self.tmp / "x")
        a = apts.create({"name": "A", "address": "ул. Ленина, 17, кв. 5"})
        self.assertEqual(apts.match({"listing": {"address": "Москва, ул. Ленина, д. 17"}})[0]["id"], a["id"])
        b = apts.create({"name": "B", "address": "Москва, ул. Королёва, 5"})
        self.assertEqual(apts.match({"listing": {"address": "Королева 5"}})[0]["id"], b["id"])
        self.assertIsNone(apts.match({"listing": {"address": "Москва, ул. Гагарина, 17"}})[0])   # same house, other street

    def test_realty_lookup_never_beats_the_listing(self):
        apts = Apartments(self.tmp / "y")
        lenina = apts.create({"name": "Ленина", "address": "Ленина 17", "codes": "1111"})
        gagarina = apts.create({"name": "Гагарина", "address": "Гагарина 25", "codes": "2222"})
        ctx = {"listing": {"item_id": 5, "address": "Москва, ул. Ленина, 17"},
               "realty": {"query": {"address": "Гагарина 25", "date": "30.11.2026", "manual": True},
                          "result": {"address": "Гагарина 25"}}}
        self.assertEqual(apts.match(ctx)[0]["id"], lenina["id"])               # the operator looked up another booking
        ctx["listing"]["address"] = "Тверская 1"
        self.assertIsNone(apts.match(ctx)[0])                                  # still not Гагарина
        no_listing = {"realty": ctx["realty"]}
        self.assertEqual(apts.match(no_listing)[0]["id"], gagarina["id"])     # a chat without a listing

    def test_manual_wins(self):
        ctx = {"apartment_id": self.mira["id"], "listing": {"item_id": 111, "address": "Ленина 17"}}
        self.assertEqual(self.apts.match(ctx), (self.mira, "manual"))
        self.assertEqual(self.apts.match({"apartment_id": "gone", "listing": {"item_id": 111}})[1], "avito_item")

    def test_item_id(self):
        self.assertEqual(self.apts.match({"listing": {"item_id": "111", "address": "somewhere else"}}), (self.lenina, "avito_item"))

    def test_address_and_alias(self):
        self.assertEqual(self.apts.match({"listing": {"item_id": 999, "address": "Москва, улица Ленина, 17"}})[0]["id"], self.lenina["id"])
        self.assertIsNone(self.apts.match({"listing": {"address": "Москва, Ленина, 170"}})[0])        # another house
        self.assertEqual(self.apts.match({"listing": {"address": "Мира пять"}})[0]["id"], self.mira["id"])
        rc = {"realty": {"query": {"address": "Ленина 17", "date": "2026-11-30"}}}   # RealtyCalendar lookup, no listing
        self.assertEqual(self.apts.match(rc)[0]["id"], self.lenina["id"])
        self.assertEqual(self.apts.match(None), (None, ""))

    def test_ambiguous(self):
        self.apts.create({"name": "Ленина 2", "address": "Ленина 17"})
        self.assertEqual(self.apts.match({"listing": {"address": "Москва, Ленина, 17"}}), (None, ""))

    def test_inactive_never_matches(self):
        self.apts.update(self.lenina["id"], {"active": False})
        self.assertIsNone(self.apts.match({"listing": {"item_id": 111}})[0])
        self.assertIsNone(self.apts.match({"listing": {"address": "Ленина 17"}})[0])
        self.assertIsNone(self.apts.match({"apartment_id": self.lenina["id"]})[0])


class EngineApartmentTests(Base):
    def setUp(self):
        super().setUp()
        self.apt = self.engine.apartments.create({**FULL, "avito_item_ids": [4123456789]})
        self.engine.apartments.set_settings("Всегда обращайся на «вы»", "ПОСЛЕ-ОБЩЕЕ ключи вернуть в сейф")

    def test_default_storage_is_in_the_data_folder(self):
        self.assertEqual(self.engine.apartments.path, self.tmp / "apartments.json")

    def test_prompt_before_passport(self):
        text = self.engine.scheme({"listing": {"item_id": 4123456789, "address": "x"}})["ai_instructions"]
        for part in ("Общие инструкции владельца", "Всегда обращайся на «вы»", "Квартира гостя: Студия на Ленина",
                     "Как добраться: От метро Сокол", "Парковка: Во дворе", "Правила дома: Не курить",
                     "Заметки для ИИ: Есть детская кроватка", "когда паспорт проверен и гость написал, что он на месте", "сначала паспорт",
                     "Не придумывай"):
            self.assertIn(part, text)
        self.assertNotIn("AFTER-", text)
        self.assertNotIn("ПОСЛЕ-ОБЩЕЕ", text)
        self.assertNotIn("SECRET", text)
        other = self.engine.scheme({"listing": {"item_id": 1, "address": "Тверская 1"}})["ai_instructions"]
        self.assertIn("Всегда обращайся", other)
        self.assertNotIn("Квартира гостя", other)

    def test_prompt_after_passport(self):
        text = self.engine.scheme({"listing": {"item_id": 4123456789}}, passport=True)["ai_instructions"]
        for part in AFTER_PARTS + ("ПОСЛЕ-ОБЩЕЕ ключи вернуть в сейф", "Как добраться: От метро Сокол",
                                   "Заметки для ИИ: Есть детская кроватка"):
            self.assertIn(part, text)
        self.assertNotIn("сначала нужно прислать паспорт", text)
        self.assertNotIn("SECRET", text)
        for passport in (False, True):
            self.assertNotIn("SECRET", prompt_text(self.apt, "g", "a", passport))

    def test_passport_fact_from_the_session_or_the_step(self):
        self.assertFalse(self.engine.passport_accepted(None))
        self.assertFalse(self.engine.passport_accepted({"state": "x", "facts": {"passport_missing": True}}))
        self.assertTrue(self.engine.passport_accepted({"state": "x", "facts": {"passport_present": True}}))
        waiting = {"state": "new_state_43", "facts": {"passport_present": False}}
        self.assertTrue(self.engine.passport_accepted(waiting, "passport_reader_passed"))   # this step sets the fact
        self.assertFalse(self.engine.passport_accepted(waiting, "passport_reader_failed_blurry"))

    def test_answer_uses_the_session_fact(self):
        seen = []
        real = self.engine.scheme
        self.engine.scheme = lambda ctx=None, passport=False, public=False: (seen.append(passport), real(ctx, passport, public))[1]
        chat = self.guest("Здравствуйте")
        self.assertEqual(seen, [False])
        session = self.store.session(chat["id"])
        session["facts"] = {**(session.get("facts") or {}), "passport_present": True}
        self.store.save_session(chat["id"], session)
        self.guest("Какой пароль от Wi-Fi?")
        self.assertEqual(seen, [False, False])                       # v13: the passport alone is not enough
        session = self.store.session(chat["id"])
        session["facts"] = {**(session.get("facts") or {}), "arrival_confirmed": True}
        self.store.save_session(chat["id"], session)
        self.guest("Какой пароль от Wi-Fi?")
        self.assertEqual(seen, [False, False, True])

    def test_live_data_only_for_declared_ids(self):
        ctx = {"listing": {"item_id": 4123456789}}
        scheme = {"variables": [{"id": k, "type": "text", "default": ""}
                                for k in ("wifi", "apartment", "parking", "codes", "checkin", "after_notes")]}
        data = self.engine.turn_data(scheme, ctx)
        self.assertEqual((data["apartment"], data["parking"]), ("Студия на Ленина", "Во дворе"))
        for key in ("wifi", "codes", "checkin", "after_notes"):                # the defaults, not the apartment's
            self.assertEqual(data[key], "", key)
        self.assertNotIn("rules", data)                                        # not declared by the scheme
        self.assertNotIn("private_notes", data)
        data = self.engine.turn_data(scheme, ctx, passport=True)
        self.assertEqual(data["wifi"], "AFTER-WIFI Lenina17 / 12345678")
        self.assertEqual(data["codes"], "AFTER-CODE сейф 4821")
        self.assertEqual(data["checkin"], "AFTER-ключи в сейфе у двери")
        self.assertNotIn("private_notes", data)

    def test_chat_view_and_manual_assignment(self):
        chat = self.guest("Здравствуйте")
        view = self.engine.chat_view(chat["id"])
        self.assertIsNone(view["apartment"])
        self.assertFalse(view["apartment_manual"])
        view = self.engine.set_apartment(chat["id"], self.apt["id"])
        self.assertEqual(view["apartment"], {"id": self.apt["id"], "name": "Студия на Ленина"})
        self.assertTrue(view["apartment_manual"])
        # an Avito refresh of the listing keeps the operator's choice
        self.engine.set_context(chat["id"], {"source": "avito", "listing": {"item_id": 5, "address": "Тверская 1"}})
        self.assertEqual(self.engine.chat_view(chat["id"])["apartment"]["id"], self.apt["id"])
        view = self.engine.set_apartment(chat["id"], None)
        self.assertIsNone(view["apartment"])
        self.assertFalse(view["apartment_manual"])
        with self.assertRaises(ValueError):
            self.engine.set_apartment(chat["id"], "nope")


class ApartmentHttpTests(Base):
    def setUp(self):
        super().setUp()
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(self, path, body=None, method=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method or ("POST" if data else "GET"),
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode() or "null") if "json" in r.headers.get("Content-Type", "") else r.status
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode() or "null")

    def test_pages(self):
        for path in ("/owner", "/ui/owner.html", "/ui/owner.js"):
            req = urllib.request.Request(self.url + path)
            with urllib.request.urlopen(req, timeout=10) as r:
                self.assertEqual(r.status, 200)

    def test_crud_preview_and_chat_assignment(self):
        status, d = self.call("/api/apartments", FULL)
        self.assertEqual(status, 200, d)
        apt_id = d["apartment"]["id"]
        self.assertEqual(self.call("/api/apartments", {"name": ""})[0], 400)
        status, d = self.call(f"/api/apartments/{apt_id}", {"parking": "Нет"}, "PUT")
        self.assertEqual((status, d["apartment"]["parking"]), (200, "Нет"))
        self.assertEqual(self.call("/api/apartments/general", {"general": "Общее правило"}, "PUT")[1]["general"], "Общее правило")
        d = self.call("/api/apartments")[1]
        self.assertEqual((d["general"], len(d["apartments"]), d["owner_password"]), ("Общее правило", 1, False))
        status, d = self.call("/api/apartments/general", {"general_after": "После паспорта: правило"}, "PUT")
        self.assertEqual((status, d), (200, {"general": "Общее правило", "general_after": "После паспорта: правило"}))
        self.assertEqual(self.call("/api/apartments/general", {"general_after": 5}, "PUT")[0], 400)
        self.assertEqual(self.call("/api/apartments/general", {}, "PUT")[0], 400)
        d = self.call(f"/api/apartments/{apt_id}/preview")[1]
        before, after = d["text_before"], d["text_after"]
        self.assertIn("Парковка: Нет", before)
        self.assertIn("Общее правило", before)
        self.assertNotIn("После паспорта: правило", before)
        self.assertNotIn("AFTER-", before)
        for part in AFTER_PARTS + ("После паспорта: правило", "Парковка: Нет"):
            self.assertIn(part, after)
        self.assertNotIn("SECRET", before + after)
        self.assertEqual(self.call("/api/apartments/names")[1]["apartments"], [{"id": apt_id, "name": FULL["name"], "active": True}])

        cid = self.guest("Здравствуйте")["id"]
        status, d = self.call(f"/api/chats/{cid}/apartment", {"apartment_id": apt_id})
        self.assertEqual((status, d["apartment"]), (200, {"id": apt_id, "name": FULL["name"]}))
        self.assertNotIn("SECRET", json.dumps(d, ensure_ascii=False))
        self.assertTrue(self.call("/api/chats")[1]["chats"][0]["apartment_manual"])
        self.assertEqual(self.call(f"/api/chats/{cid}/apartment", {"apartment_id": "nope"})[0], 400)
        self.assertIsNone(self.call(f"/api/chats/{cid}/apartment", {"apartment_id": None})[1]["apartment"])
        self.assertEqual(self.call("/api/chats/999/apartment", {"apartment_id": None})[0], 404)

        self.assertEqual(self.call(f"/api/apartments/{apt_id}", method="DELETE")[0], 200)
        self.assertEqual(self.call(f"/api/apartments/{apt_id}", method="DELETE")[0], 404)
        self.assertEqual(self.call(f"/api/apartments/{apt_id}/preview")[0], 404)

    def test_owner_password(self):
        self.config.update({"owner": {"password": "сим-сим"}})
        self.assertEqual(self.config.public()["owner"]["password"], "********")
        self.assertEqual(self.call("/api/apartments")[0], 401)
        self.assertEqual(self.call("/api/apartments", {"name": "A"})[0], 401)
        self.assertEqual(self.call("/api/apartments", headers={"X-Owner-Password": "wrong"})[0], 401)
        good = {"X-Owner-Password": urllib.request.quote("сим-сим")}
        status, d = self.call("/api/apartments", {"name": "A"}, headers=good)
        self.assertEqual(status, 200, d)
        apt_id = d["apartment"]["id"]
        self.assertTrue(self.call("/api/apartments", headers=good)[1]["owner_password"])
        self.assertEqual(self.call("/api/apartments/general", {"general": "x"}, "PUT")[0], 401)
        self.assertEqual(self.call(f"/api/apartments/{apt_id}", method="DELETE")[0], 401)
        self.assertEqual(self.call(f"/api/apartments/{apt_id}/preview")[0], 401)
        # operators still see the names and choose a chat's apartment
        self.assertEqual(self.call("/api/apartments/names")[0], 200)
        cid = self.guest("Здравствуйте")["id"]
        self.assertEqual(self.call(f"/api/chats/{cid}/apartment", {"apartment_id": apt_id})[0], 200)
        # the password itself can be changed only with the password
        self.assertEqual(self.call("/api/settings", {"owner": {"password": ""}}, "PUT")[0], 401)
        self.assertEqual(self.call("/api/settings", {"owner": {"password": "********"}, "ai_mode": "off"}, "PUT")[0], 200)
        self.assertEqual(self.call("/api/settings", {"owner": {"password": ""}}, "PUT", good)[0], 200)
        self.assertEqual(self.call("/api/apartments")[0], 200)

    def test_save_failure_is_a_readable_500(self):
        with mock.patch.object(ap.os, "replace", side_effect=PermissionError(13, "Access is denied")), \
                mock.patch.object(ap.time, "sleep"):
            status, d = self.call("/api/apartments", {"name": "A"})
        self.assertEqual(status, 500)
        self.assertIn("could not be saved", d["error"])
        self.assertEqual(self.call("/api/apartments")[1]["apartments"], [])

    def test_settings_sections_must_be_objects(self):
        for body in ({"owner": "x"}, {"owner": {"password": 5}}, {"telegram": []}, {"avito": {"cancellation": 3}}):
            status, d = self.call("/api/settings", body, "PUT")
            self.assertEqual(status, 400, (body, d))

    def test_wrong_passwords_lock_for_a_while(self):
        self.config.update({"owner": {"password": "right"}})
        for _ in range(4):
            self.assertEqual(self.call("/api/apartments", headers={"X-Owner-Password": "bad"})[0], 401)
        status, d = self.call("/api/apartments", headers={"X-Owner-Password": "bad"})
        self.assertEqual(status, 429, d)
        self.assertEqual(self.call("/api/apartments", headers={"X-Owner-Password": "right"})[0], 429)   # even the right one
        self.assertEqual(self.call("/api/apartments/names")[0], 200)                                  # operators still work

    def test_cross_site_and_foreign_host_refused(self):
        evil = {"Origin": "https://evil.example"}
        self.assertEqual(self.call("/api/apartments", {"name": "A"}, headers=evil)[0], 403)
        self.assertEqual(self.call("/api/apartments/general", {"general": "x"}, "PUT", evil)[0], 403)
        apt_id = self.engine.apartments.create({"name": "A"})["id"]
        self.assertEqual(self.call(f"/api/apartments/{apt_id}", method="DELETE", headers=evil)[0], 403)
        self.assertEqual(self.call(f"/api/apartments/{apt_id}", method="DELETE",
                                   headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.call("/api/apartments", headers={"Host": "evil.example"})[0], 421)
        self.assertEqual(self.call(f"/api/apartments/{apt_id}", method="DELETE", headers={"Host": "evil.example"})[0], 421)
        cid = self.guest("Здравствуйте")["id"]
        self.assertEqual(self.call(f"/api/chats/{cid}/apartment", {"apartment_id": apt_id}, headers=evil)[0], 403)
        self.assertEqual(len(self.engine.apartments.all()), 1)


if __name__ == "__main__":
    unittest.main()
