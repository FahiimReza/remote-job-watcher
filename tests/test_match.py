"""Unit tests for matching, location filtering, sources, and seen-state logic."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import job_watcher as jw  # noqa: E402


def make_job(
    title: str,
    description: str = "",
    location: str = "Remote",
    tags: tuple[str, ...] = (),
    job_types: tuple[str, ...] = (),
    source: str = "Test",
    job_id: str = "test:1",
) -> jw.Job:
    return jw.Job(
        id=job_id,
        title=title,
        company="Acme",
        url="https://example.test/job",
        location=location,
        source=source,
        description=description,
        tags=tags,
        job_types=job_types,
    )


class MatchTests(unittest.TestCase):
    def test_bd_role_matches_with_title_anchor(self) -> None:
        result = jw.match_job(
            make_job(
                "Business Development Associate",
                "Own outbound prospecting and lead generation for SaaS accounts.",
            )
        )
        self.assertIsNotNone(result)
        assert result is not None
        self.assertIn("Business Development", result.categories)

    def test_bd_description_alone_cannot_add_category(self) -> None:
        result = jw.match_job(
            make_job(
                "Backend Engineer",
                "Build Python APIs. Work with outbound partnerships and "
                "account management on cold outreach.",
            )
        )
        self.assertIsNotNone(result)
        assert result is not None
        self.assertNotIn("Business Development", result.categories)

    def test_senior_and_manager_titles_are_excluded(self) -> None:
        for title in (
            "Senior Business Development Manager",
            "Business Development Manager",
            "Sales Director",
            "Staff Sales Development Representative",
        ):
            self.assertIsNone(jw.match_job(make_job(title, "business development")))

    def test_lead_generation_title_is_not_treated_as_senior(self) -> None:
        result = jw.match_job(
            make_job(
                "Lead Generation Specialist",
                "Entry level role running outbound campaigns.",
            )
        )
        self.assertIsNotNone(result)
        assert result is not None
        self.assertIn("Business Development", result.categories)

    def test_representative_counts_as_level_signal(self) -> None:
        result = jw.match_job(
            make_job("Business Development Representative", "b2b sales team")
        )
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.level_match, "representative")

    def test_two_specific_skills_match_without_level_term(self) -> None:
        result = jw.match_job(
            make_job("Platform Developer", "Strong python and react experience.")
        )
        self.assertIsNotNone(result)

    def test_single_skill_without_level_term_is_rejected(self) -> None:
        self.assertIsNone(jw.match_job(make_job("Platform Developer", "python only")))


class LocationTests(unittest.TestCase):
    def test_remotive_style_blocked_locations(self) -> None:
        for location in (
            "USA",
            "US Only",
            "USA, Canada, USA timezones",
            "Germany",
            "Germany only",
            "UK",
            "Europe",
            "Remote, US",
            "EMEA",
        ):
            job = make_job(
                "Junior Python Developer",
                "entry level python role",
                location=location,
            )
            self.assertIsNone(jw.match_job(job), msg=f"{location!r} should be blocked")

    def test_worldwide_and_mixed_locations_pass(self) -> None:
        for location in (
            "Worldwide",
            "Remote",
            "Anywhere",
            "Europe, Asia",
            "Paris",
            "Remote, Worldwide",
        ):
            job = make_job(
                "Junior Python Developer",
                "entry level python role",
                location=location,
            )
            self.assertIsNotNone(
                jw.match_job(job), msg=f"{location!r} should be allowed"
            )


class SortTests(unittest.TestCase):
    def test_ai_priority_sorts_before_non_ai_level_signal(self) -> None:
        with_level = jw.MatchResult(
            job=make_job("BD Rep", job_id="test:2"),
            categories=("Business Development",),
            matched_skills=("b2b sales",),
            level_match="representative",
        )
        no_level = jw.MatchResult(
            job=make_job("ML Engineer", job_id="test:3"),
            categories=("ML/Data",),
            matched_skills=("pytorch", "transformers"),
            level_match=None,
        )
        ordered = jw.sort_matches([with_level, no_level])
        self.assertEqual(ordered[0].job.id, "test:3")

    def test_legal_and_meal_false_positives_are_excluded(self) -> None:
        self.assertIsNone(jw.match_job(make_job("Legal Advisor", "LLM degree required")))
        self.assertIsNone(jw.match_job(make_job("MEAL Officer", "Monitoring and evaluation")))

    def test_same_signal_prefers_earlier_category(self) -> None:
        tech = jw.MatchResult(
            job=make_job("ML Intern", job_id="test:4"),
            categories=("ML/Data",),
            matched_skills=("pytorch",),
            level_match="intern",
        )
        bd = jw.MatchResult(
            job=make_job("BD Intern", job_id="test:5"),
            categories=("Business Development",),
            matched_skills=("b2b sales",),
            level_match="intern",
        )
        ordered = jw.sort_matches([bd, tech])
        self.assertEqual(ordered[0].job.id, "test:4")


class ParserTests(unittest.TestCase):
    def test_remoteok_skips_legal_notice(self) -> None:
        payload = [
            {"last_updated": "today", "legal": "terms"},
            {
                "id": "123",
                "position": "Junior Python Developer",
                "company": "Acme",
                "location": "Worldwide",
                "url": "https://remoteok.com/remote-jobs/123",
                "description": "<p>Remote entry level python role</p>",
                "tags": ["python"],
            },
        ]
        jobs = jw.parse_remoteok_jobs(payload)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].id, "remoteok:123")
        self.assertEqual(jobs[0].source, "RemoteOK")

    def test_jobicy_parses_expected_fields(self) -> None:
        payload = {
            "jobs": [
                {
                    "id": 42,
                    "url": "https://jobicy.com/jobs/42",
                    "jobTitle": "Sales Development Representative",
                    "companyName": "Acme",
                    "jobGeo": "Worldwide",
                    "jobType": ["Contract"],
                    "jobIndustry": ["Sales"],
                    "jobDescription": "<p>Entry level outbound role</p>",
                }
            ]
        }
        jobs = jw.parse_jobicy_jobs(payload)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].id, "jobicy:42")
        self.assertEqual(jobs[0].job_types, ("Contract",))

    def test_himalayas_joins_location_restrictions(self) -> None:
        payload = {
            "jobs": [
                {
                    "title": "Junior Backend Engineer",
                    "companyName": "Acme",
                    "applicationLink": "https://himalayas.app/jobs/1",
                    "guid": "https://himalayas.app/jobs/1",
                    "locationRestrictions": ["United States", "Canada"],
                    "categories": ["Python", "Back-End-Developer"],
                    "employmentType": "Full Time",
                    "description": "<p>entry level python</p>",
                },
                {
                    "title": "Junior Data Engineer",
                    "companyName": "Acme",
                    "applicationLink": "https://himalayas.app/jobs/2",
                    "guid": "https://himalayas.app/jobs/2",
                    "locationRestrictions": [],
                    "categories": [],
                    "description": "<p>entry level python</p>",
                },
            ]
        }
        jobs = jw.parse_himalayas_jobs(payload)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].location, "United States, Canada")
        self.assertEqual(jobs[1].location, "Worldwide")
        self.assertIn("Back End Developer", jobs[0].tags)

    def test_arbeitnow_only_keeps_remote(self) -> None:
        payload = {
            "data": [
                {
                    "slug": "remote-job",
                    "title": "Junior Python Developer",
                    "company_name": "Acme",
                    "location": "Remote",
                    "url": "https://www.arbeitnow.com/jobs/1",
                    "description": "python",
                    "remote": True,
                    "tags": [],
                    "job_types": ["full-time"],
                },
                {
                    "slug": "office-job",
                    "title": "Junior Python Developer",
                    "company_name": "Acme",
                    "location": "Berlin",
                    "url": "https://www.arbeitnow.com/jobs/2",
                    "description": "python",
                    "remote": False,
                    "tags": [],
                    "job_types": [],
                },
            ]
        }
        jobs = jw.parse_arbeitnow_jobs(payload)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].id, "arbeitnow:remote-job")

    def test_arbeitnow_pagination_follows_next_link(self) -> None:
        pages = [
            {
                "data": [
                    {
                        "slug": "a",
                        "title": "A",
                        "company_name": "Acme",
                        "location": "Remote",
                        "url": "https://www.arbeitnow.com/jobs/a",
                        "description": "python",
                        "remote": True,
                        "tags": [],
                        "job_types": [],
                    }
                ],
                "links": {"next": "https://www.arbeitnow.com/api/job-board-api?page=2"},
            },
            {
                "data": [
                    {
                        "slug": "b",
                        "title": "B",
                        "company_name": "Acme",
                        "location": "Remote",
                        "url": "https://www.arbeitnow.com/jobs/b",
                        "description": "python",
                        "remote": True,
                        "tags": [],
                        "job_types": [],
                    }
                ],
                "links": {"next": None},
            },
        ]
        with mock.patch.object(jw, "_get_json", side_effect=pages) as get_json:
            jobs = jw.fetch_arbeitnow_jobs(mock.sentinel.session)
        self.assertEqual([job.id for job in jobs], ["arbeitnow:a", "arbeitnow:b"])
        self.assertEqual(get_json.call_count, 2)

    def test_arbeitnow_pagination_respects_page_cap(self) -> None:
        next_link = "https://www.arbeitnow.com/api/job-board-api?page={page}"
        payloads = [
            {
                "data": [
                    {
                        "slug": f"job-{page}",
                        "title": "Dev",
                        "company_name": "Acme",
                        "location": "Remote",
                        "url": f"https://www.arbeitnow.com/jobs/{page}",
                        "description": "python",
                        "remote": True,
                        "tags": [],
                        "job_types": [],
                    }
                ],
                "links": {"next": next_link.format(page=page + 1)},
            }
            for page in range(1, jw.ARBEITNOW_MAX_PAGES + 3)
        ]
        with mock.patch.object(jw, "_get_json", side_effect=payloads) as get_json:
            jobs = jw.fetch_arbeitnow_jobs(mock.sentinel.session)
        self.assertEqual(len(jobs), jw.ARBEITNOW_MAX_PAGES)
        self.assertEqual(get_json.call_count, jw.ARBEITNOW_MAX_PAGES)


class BdjobsAndAITests(unittest.TestCase):
    def test_parse_bdjobs_jobs_maps_fields(self) -> None:
        payload = {
            "data": [
                {
                    "Jobid": "1570194",
                    "jobTitle": "Applied AI Engineer",
                    "companyName": "Envobyte Ltd.",
                    "location": "Anywhere in Bangladesh",
                    "deadline": "Jan 22, 2027",
                    "experience": "1 to 2 years",
                    "JobType": "FullTime",
                    "WorkPlace": "Home",
                    "Salary": "--",
                    "jobDescription": "<p>Build LLM agents</p>",
                    "eduRec": "<p>BSc in CSE</p>",
                }
            ]
        }
        jobs = jw.parse_bdjobs_jobs(payload)
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(job.id, "bdjobs:1570194")
        self.assertEqual(job.source, "Bdjobs")
        self.assertEqual(job.region, "BD")
        self.assertEqual(job.workplace, "Work from home")
        self.assertEqual(job.salary, "")
        self.assertEqual(job.deadline, "Jan 22, 2027")
        self.assertEqual(job.url, "https://jobs.bdjobs.com/jobdetails/?jobid=1570194")

    def test_enrich_bdjobs_job_merges_skills_and_metadata(self) -> None:
        base = jw.Job(
            id="bdjobs:1570194",
            title="Applied AI Engineer",
            company="Envobyte Ltd.",
            url="https://jobs.bdjobs.com/jobdetails/?jobid=1570194",
            location="Bangladesh",
            source="Bdjobs",
            description="",
            region="BD",
        )
        details = {
            "data": [
                {
                    "JobFound": "True",
                    "JobDescription": "<p>Build agentic coding workflows with Python.</p>",
                    "SkillsRequired": "Python, PyTorch, Generative AI",
                    "SuggestedSkills": "LangChain",
                    "JobNature": "Full Time",
                    "JobWorkPlace": "Work from home",
                    "JobSalaryRangeText": "Tk. 40000 - 60000 (Monthly)",
                    "Deadline": "Jan 22, 2027",
                    "JobLocation": "Dhaka",
                }
            ]
        }
        enriched = jw.enrich_bdjobs_job(base, details)
        self.assertIn("LangChain", enriched.tags)
        self.assertIn("PyTorch", enriched.tags)
        self.assertEqual(enriched.salary, "Tk. 40000 - 60000 (Monthly)")
        self.assertEqual(enriched.location, "Dhaka")
        self.assertEqual(enriched.workplace, "Work from home")

    def test_agentic_and_vibecoding_roles_match_ai_category(self) -> None:
        job = make_job(
            "AI Vibe Coding Intern",
            "Work on agentic coding, prompt engineering, and Claude Code workflows.",
            location="Dhaka",
            source="Bdjobs",
        )
        result = jw.match_job(job)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.primary_category, "AI / Agentic")
        self.assertEqual(result.level_match, "intern")

    def test_ai_category_sorts_before_fullstack_same_level(self) -> None:
        fullstack = jw.MatchResult(
            job=make_job("Full-Stack Intern", job_id="test:fs"),
            categories=("Full-Stack",),
            matched_skills=("react",),
            level_match="intern",
        )
        ai = jw.MatchResult(
            job=make_job("AI Engineer Intern", job_id="test:ai"),
            categories=("AI / Agentic",),
            matched_skills=("llm",),
            level_match="intern",
        )
        ordered = jw.sort_matches([fullstack, ai])
        self.assertEqual(ordered[0].job.id, "test:ai")

    def test_build_embed_has_structured_fields_and_bd_flag(self) -> None:
        job = jw.Job(
            id="bdjobs:42",
            title="AI Engineer Intern",
            company="Dhaka AI",
            url="https://jobs.bdjobs.com/jobdetails/?jobid=42",
            location="Dhaka",
            source="Bdjobs",
            description="agentic coding and python",
            workplace="Office",
            salary="Tk. 15000 (Monthly)",
            deadline="Jan 30, 2027",
            experience="Fresher",
            region="BD",
        )
        result = jw.match_job(job)
        self.assertIsNotNone(result)
        assert result is not None
        embed = jw.build_embed(result)
        self.assertTrue(embed["title"].startswith("🇧🇩 "))
        self.assertEqual(embed["color"], jw.EMBED_COLOR_AI)
        self.assertIn("\n", embed["description"])
        field_names = [f["name"] for f in embed["fields"]]
        self.assertIn("📍 Location", field_names)
        self.assertIn("🏠 Workplace", field_names)
        self.assertIn("💰 Salary", field_names)
        self.assertIn("⏰ Deadline", field_names)
        self.assertIn("🔗 Source", field_names)
        self.assertGreater(
            jw._embed_char_count(embed),
            len(embed["title"]) + len(embed["description"]),
        )


class SeenStateTests(unittest.TestCase):
    def test_merge_dedupes_and_caps_newest_entries(self) -> None:
        existing = ["a", "b"]
        merged = jw.merge_seen(existing, ["b", "c", "d"])
        self.assertEqual(merged, ["a", "b", "c", "d"])

    def test_seen_loader_accepts_int_ids(self) -> None:
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seen.json"
            path.write_text(json.dumps(["x", 7, None, "x"]), encoding="utf-8")
            self.assertEqual(jw.load_seen(path), ["x", "7"])


if __name__ == "__main__":
    unittest.main()
