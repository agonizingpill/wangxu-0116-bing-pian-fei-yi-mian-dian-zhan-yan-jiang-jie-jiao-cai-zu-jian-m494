"""Re-plan unfinished teaching phases when a source booklet is withdrawn mid-show."""
from runtime.errors import BusinessError
from tests.workshop import BenchCase


class ReissueTests(BenchCase):
    def withdraw(self,booklet="BOOK-ALT",holder="Neighborhood bench team",epoch=1):
        return self.call("source-permission",{
            "booklet":booklet,"holder":holder,"epoch":epoch,"state":"withdrawn",
            "licence_until":"2027-03-01","reason":"Holder pauses consent"},"admin")

    def reissue(self,code="PACK-RENEW",station="STATION-OPEN"):
        return self.call("pack-reissue",{"station":station,"code":code})

    def select(self,suffix,excerpt,seen,selected):
        self.sight(suffix,excerpt=excerpt,seen=seen,received=seen)
        return self.mark(suffix,selected=selected,received=selected)

    def test_withdrawal_after_a_witnessed_phase_replans_only_remaining_phases(self):
        self.issue()
        self.advance()
        self.select("MOV","PART-JIG","2026-12-12T09:04:00Z","2026-12-12T09:06:00Z")
        self.withdraw()
        renewed=self.reissue()
        phases={row["phase"]:row for row in renewed["fragments"]}
        self.assertNotIn("motion",phases)
        self.assertEqual([row["excerpt"] for row in renewed["fragments"]
                          if row["variant"]=="primary"],["PART-TABLE","PART-RESET"])
        self.assertEqual(renewed["carried"],
                         [{"phase":"motion","excerpt":"PART-JIG","minutes":6,"source_open":False}])
        self.assertEqual(renewed["remaining_minutes"],6)
        self.assertEqual(renewed["pack"]["min_total"],5)
        stale=self.call("pack-inspect",{"pack":"PACK-CUR"},"viewer")
        self.assertEqual(stale["pack"]["state"],"superseded")

    def test_superseded_pack_keeps_its_witnesses_but_skips_late_records(self):
        self.issue()
        self.advance()
        self.select("MOV","PART-JIG","2026-12-12T09:04:00Z","2026-12-12T09:06:00Z")
        self.withdraw()
        self.reissue()
        with self.assertRaisesRegex(BusinessError,"superseded"):
            self.sight("LATE",excerpt="PART-JIG")
        receipts=self.call("station-receipts",{"station":"STATION-OPEN"})
        self.assertEqual([row["id"] for row in receipts["latest_receipts"] if row["id"]=="SEEN-MOV"],
                         ["SEEN-MOV"])

    def test_reauthorization_winning_the_race_keeps_the_phase_in_the_old_pack(self):
        self.issue()
        self.advance()
        self.select("MOV","PART-JIG","2026-12-12T09:04:00Z","2026-12-12T09:06:00Z")
        self.withdraw()
        # Re-sign first: the booklet is open again, so no re-plan is needed and the pack stays current.
        self.call("source-permission",{
            "booklet":"BOOK-ALT","holder":"Neighborhood bench team","epoch":2,"state":"open",
            "licence_until":"2027-03-01","reason":"Consent returned"},"admin")
        kept=self.call("pack-inspect",{"pack":"PACK-CUR"},"viewer")
        self.assertEqual(kept["pack"]["state"],"issued")
        jig=next(row for row in kept["fragments"] if row["excerpt"]=="PART-JIG")
        self.assertIn("epoch revoked",jig["blocked"])
        # A later re-plan must still preserve the already witnessed motion phase.
        self.withdraw(epoch=3)
        renewed=self.reissue()
        self.assertEqual([item["excerpt"] for item in renewed["carried"]],["PART-JIG"])
        self.assertNotIn("PART-JIG",[row["excerpt"] for row in renewed["fragments"]])

    def test_replanning_reports_a_shortage_when_remaining_budget_cannot_cover_phases(self):
        # The issued pack takes the higher-posterior PART-JIG (six minutes) for motion.
        # Four minutes remain after it is witnessed; when BOOK-ALT is withdrawn the only
        # eligible setup+cleanup pair (BOOK-CORE) needs five, so the re-plan fails.
        self.call("source-catalogue",{
            "code":"PART-SETUPALT","booklet":"BOOK-ALT","kind":"setup","minutes":2,
            "caption":"Quick jig alignment","level":1,"page":21})
        self.call("station-book",{
            "station":"STATION-TIGHT","credential":"BADGE-NEW","craft":"CRAFT-PLEAT",
            "audience_level":1,"mins":10,
            "starts":"2026-12-12T13:00:00Z","ends":"2026-12-12T13:20:00Z"})
        tight=self.call("pack-issue",{"station":"STATION-TIGHT","code":"PACK-TIGHT"})
        self.assertEqual(next(row["excerpt"] for row in tight["fragments"]
                              if row["phase"]=="motion" and row["variant"]=="primary"),"PART-JIG")
        self.call("station-advance",{"station":"STATION-TIGHT","revision":1,"state":"live",
                                     "when":"2026-12-12T13:00:00Z","witness":"WIT-CHANGE"})
        self.sight("MOV",pack="PACK-TIGHT",excerpt="PART-JIG",
                   seen="2026-12-12T13:04:00Z",received="2026-12-12T13:05:00Z")
        self.mark("MOV",selected="2026-12-12T13:06:00Z",received="2026-12-12T13:07:00Z")
        self.withdraw()
        with self.assertRaisesRegex(BusinessError,"cannot cover every unfinished phase"):
            self.reissue(code="PACK-FAIL",station="STATION-TIGHT")
        # The failed re-plan leaves the original pack and its witnesses in place.
        self.assertEqual(self.call("pack-inspect",{"pack":"PACK-TIGHT"})["pack"]["state"],"issued")

    def test_replanning_names_phases_with_no_authorised_candidate(self):
        self.issue()
        self.advance()
        self.select("MOV","PART-JIG","2026-12-12T09:04:00Z","2026-12-12T09:06:00Z")
        # Withdrawing both booklets leaves setup and cleanup without any usable excerpt.
        self.withdraw()
        self.call("source-permission",{
            "booklet":"BOOK-CORE","holder":"Golden grain association","epoch":1,"state":"withdrawn",
            "licence_until":"2027-04-30","reason":"Rights desk update"},"admin")
        with self.assertRaisesRegex(BusinessError,"uncovered phases setup,cleanup"):
            self.reissue()

    def test_collection_gathers_packs_and_masks_the_revoked_source(self):
        self.issue()
        self.advance()
        self.select("MOV","PART-JIG","2026-12-12T09:04:00Z","2026-12-12T09:06:00Z")
        self.withdraw()
        renewed=self.reissue()
        for suffix,excerpt,seen in (
            ("SET","PART-TABLE","2026-12-12T09:08:00Z"),
            ("END","PART-RESET","2026-12-12T09:10:00Z"),
        ):
            self.sight(suffix,pack=renewed["pack"]["code"],excerpt=excerpt,seen=seen,received=seen)
            self.mark(suffix,selected=seen,received=seen)
        self.advance("finished",2,"2026-12-12T09:20:00Z")
        dossier=self.call("pack-collect",{"pack":renewed["pack"]["code"]})
        self.assertEqual(dossier["pack"]["state"],"collected")
        by_phase={row["phase"]:row for row in dossier["selected"]}
        self.assertEqual(sorted(by_phase),["cleanup","motion","setup"])
        self.assertEqual(sum(row["minutes"] for row in dossier["selected"]),11)
        hidden=by_phase["motion"]
        self.assertEqual(hidden["excerpt"],"PART-JIG")
        self.assertEqual(hidden["source_state"],"withdrawn")
        self.assertNotIn("booklet",hidden)
        self.assertNotIn("page",hidden)
        shown=by_phase["setup"]
        self.assertEqual(shown["booklet"],"BOOK-CORE")
        self.assertEqual(shown["page"],2)
        self.assertEqual(shown["source_state"],"open")

    def test_reissue_requires_a_live_or_booked_station_with_an_issued_pack(self):
        with self.assertRaisesRegex(BusinessError,"no issued evidence pack"):
            self.call("pack-reissue",{"station":"STATION-OPEN","code":"PACK-NONE"})
        self.issue()
        self.advance("cancelled")
        with self.assertRaisesRegex(BusinessError,"re-plan evidence"):
            self.reissue()

    def test_reissue_refuses_once_every_phase_is_already_selected(self):
        self.issue()
        self.advance()
        for suffix,item,seen in (("MOV","PART-JIG","2026-12-12T09:04:00Z"),
                                 ("SET","PART-TABLE","2026-12-12T09:08:00Z"),
                                 ("END","PART-RESET","2026-12-12T09:10:00Z")):
            self.select(suffix,item,seen,seen)
        with self.assertRaisesRegex(BusinessError,"already holds a witnessed selection"):
            self.reissue()
