"""Shared multi-word, synonym, and boundary-safe skill matcher.

Handles verbose resume phrasing (e.g. "RESTful web services with FastAPI",
"PostgreSQL & relational database design", "React.js hooks") while keeping
strict word boundaries so short tokens ("r", "c", "go", "ai", "js") never
false-match inside unrelated words ("React", "Cloud", "MongoDB").
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, List, Set

from backend.app.config import settings

TAXONOMY_FILE = settings.APP_DIR / "data" / "skills_taxonomy.json"

# Canonical skill cluster -> multi-word phrases, abbreviations, and direct synonyms.
_SYNONYM_CLUSTERS: Dict[str, List[str]] = {
    "rest api & microservices": [
        "rest", "rest api", "rest apis", "restful", "restful api", "restful apis",
        "restful web services", "web services", "http api", "http apis", "api development",
        "api design", "microservices", "microservice", "microservice architecture",
        "backend apis", "fastapi", "django rest framework", "drf", "flask api",
        "spring boot", "express.js", "expressjs", "graphql", "grpc",
    ],
    "sql": [
        "sql", "structured query language", "relational database", "relational databases",
        "rdbms", "postgresql", "postgres", "psql", "mysql", "mariadb", "sqlite",
        "sqlite3", "oracle sql", "pl/sql", "t-sql", "sql server", "mssql",
        "database querying", "query optimization", "database design",
    ],
    "nosql": [
        "nosql", "document database", "document db", "key-value store", "mongodb",
        "mongo", "cassandra", "dynamodb", "redis", "couchdb",
    ],
    "oop & design patterns": [
        "oop", "oops", "object oriented programming", "object-oriented programming",
        "object oriented design", "object-oriented design", "solid principles",
        "solid", "design patterns", "clean architecture", "low level design",
        "low-level design", "lld", "software design", "software architecture",
    ],
    "data structures & algorithms": [
        "dsa", "data structures", "algorithms", "data structures and algorithms",
        "problem solving", "competitive programming", "time complexity", "big o",
        "dynamic programming", "graph algorithms", "trees and graphs",
    ],
    "operating systems & networking": [
        "os", "operating system", "operating systems", "computer networks",
        "computer networking", "networking", "tcp/ip", "tcp", "udp", "linux",
        "unix", "ubuntu", "debian", "rhel", "centos", "posix", "multithreading",
        "concurrency", "systems programming", "socket programming", "dns", "http/https",
    ],
    "cloud architecture": [
        "cloud", "cloud computing", "cloud architecture", "cloud infrastructure",
        "cloud native", "cloud-native", "aws", "azure", "gcp", "google cloud",
        "google cloud platform", "serverless", "multi-cloud", "iaas", "paas",
        "distributed systems", "auto-scaling", "high availability",
    ],
    "network security & cryptography": [
        "cybersecurity", "cyber security", "information security", "infosec",
        "network security", "cryptography", "encryption", "tls", "ssl", "zero trust",
        "ids/ips", "firewall", "firewalls", "iam", "siem", "soc", "vpn", "ipsec",
    ],
    "application security": [
        "appsec", "application security", "web security", "api security", "vapt",
        "penetration testing", "ethical hacking", "owasp", "owasp top 10", "xss",
        "csrf", "oauth", "oauth2", "jwt", "secure coding", "vulnerability assessment",
    ],
    "monitoring & observability": [
        "observability", "monitoring", "logging", "distributed tracing", "metrics",
        "prometheus", "grafana", "datadog", "opentelemetry", "elk", "kibana",
        "logstash", "splunk", "slo", "sli", "alerting", "apm",
    ],
    "qa & test automation": [
        "qa", "quality assurance", "software testing", "test automation",
        "automated testing", "unit testing", "integration testing",
        "end-to-end testing", "e2e testing", "e2e", "selenium", "playwright",
        "cypress", "pytest", "junit", "testng", "vitest", "jest", "sdet",
        "regression testing", "manual testing", "api testing", "postman",
    ],
    "ci/cd": [
        "ci/cd", "cicd", "ci cd", "continuous integration", "continuous deployment",
        "continuous delivery", "jenkins", "github actions", "gitlab ci", "circleci",
        "build pipeline", "deployment pipeline", "release automation", "devops",
    ],
    "data visualization": [
        "data visualization", "data viz", "dashboards", "dashboarding", "reporting",
        "business intelligence", "power bi", "powerbi", "tableau", "matplotlib",
        "seaborn", "plotly", "looker", "metabase",
    ],
    "machine learning": [
        "ml", "machine learning", "supervised learning", "unsupervised learning",
        "deep learning", "neural networks", "neural network", "predictive modeling",
        "scikit-learn", "sklearn", "pytorch", "tensorflow", "keras",
        "statistical modeling", "feature engineering", "model training",
    ],
    "natural language processing": [
        "nlp", "natural language processing", "text mining", "llm", "llms",
        "large language models", "generative ai", "genai", "rag",
        "retrieval augmented generation", "transformers", "bert", "embeddings",
        "langchain", "prompt engineering",
    ],
    "computer vision": [
        "computer vision", "image processing", "object detection", "opencv",
        "cnn", "yolo", "image segmentation", "mediapipe", "ocr",
    ],
    "blockchain & distributed ledger": [
        "blockchain", "web3", "dlt", "smart contracts", "smart contract",
        "solidity", "ethereum", "defi", "evm", "distributed ledger", "hardhat",
    ],
    "bioinformatics & genomics": [
        "bioinformatics", "genomics", "computational biology", "ngs",
        "dna sequencing", "rna-seq", "variant calling", "nextflow", "snakemake",
    ],
    "database security": [
        "database security", "db security", "sql injection", "sql injection prevention",
        "data masking", "encryption at rest", "row level security", "rls",
        "database auditing",
    ],
    "git & version control": [
        "git", "github", "gitlab", "bitbucket", "version control", "source control",
    ],
    "javascript": [
        "javascript", "js", "ecmascript", "es6", "es6+", "vanilla js", "vanilla javascript",
        "dom manipulation",
    ],
    "typescript": ["typescript", "ts", "typed javascript"],
    "react": [
        "react", "reactjs", "react.js", "react js", "jsx", "react hooks",
        "next.js", "nextjs", "react native",
    ],
    "node.js": [
        "node", "nodejs", "node.js", "node js", "express", "express.js", "expressjs", "nestjs",
    ],
    "python": [
        "python", "python3", "python 3", "django", "fastapi", "flask", "pandas", "numpy", "pytest",
    ],
    "java": [
        "java", "java 8", "java 11", "java 17", "java 21", "java8", "jdk", "jvm",
        "j2ee", "spring", "spring boot", "hibernate",
    ],
    "docker": [
        "docker", "dockerfile", "docker-compose", "docker compose",
        "containerization", "containers", "containerized",
    ],
    "kubernetes": [
        "kubernetes", "k8s", "kube", "helm", "eks", "aks", "gke",
        "container orchestration",
    ],
    "aws": [
        "aws", "amazon web services", "ec2", "s3", "aws lambda", "lambda",
        "rds", "ecs", "eks", "cloudwatch", "iam", "vpc",
    ],
    "azure": ["azure", "microsoft azure", "azure devops", "aks"],
    "gcp": ["gcp", "google cloud", "google cloud platform", "gke", "bigquery", "cloud run"],
    "html": ["html", "html5", "semantic html"],
    "css": [
        "css", "css3", "tailwind", "tailwind css", "tailwindcss", "sass", "scss",
        "flexbox", "css grid", "responsive design", "bootstrap",
    ],
    "postgresql": ["postgresql", "postgres", "psql", "pg"],
    "mongodb": ["mongodb", "mongo", "mongoose", "document database", "document db"],
    "android": ["android", "android studio", "android sdk", "kotlin", "jetpack compose"],
    "ios": ["ios", "ios sdk", "swift", "swiftui", "xcode", "uikit"],
    "c++": ["c++", "cpp", "c++11", "c++17", "c++20", "stl"],
    "golang": ["golang", "go lang", "go programming"],
    "product analytics": [
        "product analytics", "amplitude", "mixpanel", "ga4", "google analytics",
        "a/b testing", "funnel analysis", "cohort analysis",
    ],
    "data analysis & pandas": [
        "pandas", "data analysis", "data analytics", "data wrangling",
        "data cleaning", "numpy", "jupyter", "eda",
    ],
    "siem": ["siem", "splunk", "qradar", "microsoft sentinel", "azure sentinel", "log analysis"],
}

_STOP_WORDS = {"and", "the", "for", "with", "using", "from", "into", "over", "via", "exp", "years", "year", "basic", "advanced", "strong", "knowledge", "experience", "skills", "skill"}


def _normalize_phrase(raw: str) -> str:
    return re.sub(r"\s+", " ", (raw or "").strip().lower())


def _contains_term(haystack: str, term: str) -> bool:
    """Strict boundary match so short skills ('r', 'c', 'go', 'js') never match inside words."""
    clean_t = _normalize_phrase(term)
    clean_h = _normalize_phrase(haystack)
    if not clean_t or not clean_h:
        return False
    if clean_t == clean_h:
        return True
    # Single-char tokens must match exact token equality (never substring inside another phrase like "React")
    if len(clean_t) == 1:
        return bool(re.search(r"(?<![a-z0-9+#.])" + re.escape(clean_t) + r"(?![a-z0-9+#.])", clean_h)) and clean_h == clean_t
    return bool(re.search(r"(?<![a-z0-9])" + re.escape(clean_t) + r"(?![a-z0-9])", clean_h))


@lru_cache(maxsize=1)
def _load_taxonomy_aliases() -> Dict[str, Set[str]]:
    alias_map: Dict[str, Set[str]] = {}
    for canonical, terms in _SYNONYM_CLUSTERS.items():
        s = alias_map.setdefault(canonical, set())
        s.add(canonical)
        for t in terms:
            s.add(_normalize_phrase(t))

    if TAXONOMY_FILE.exists():
        try:
            data = json.loads(Path(TAXONOMY_FILE).read_text(encoding="utf-8"))
            for item in data.get("skills", []):
                cname = _normalize_phrase(item.get("name", ""))
                if not cname:
                    continue
                s = alias_map.setdefault(cname, set())
                s.add(cname)
                for a in item.get("aliases") or []:
                    norm_a = _normalize_phrase(str(a))
                    if norm_a:
                        s.add(norm_a)
        except Exception:
            pass
    return alias_map


def _expand_target_aliases(target_norm: str) -> Set[str]:
    alias_map = _load_taxonomy_aliases()
    out: Set[str] = {target_norm}
    if target_norm in alias_map:
        out.update(alias_map[target_norm])
    # Also match if target_norm itself is a known alias of a canonical cluster
    for canonical, terms in alias_map.items():
        if target_norm in terms:
            out.add(canonical)
            out.update(terms)
    return {t for t in out if t}


def _tokens(text: str) -> Set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9+#.]+", _normalize_phrase(text))
        if len(tok) >= 3 and tok not in _STOP_WORDS
    }


def skill_matches(candidate_skills: Iterable[str], target_skill: str) -> bool:
    """Return True if any candidate skill/phrase satisfies target_skill (exact, alias, or multi-word overlap)."""
    t = _normalize_phrase(target_skill)
    if not t:
        return False

    cand_list = [_normalize_phrase(s) for s in candidate_skills if str(s or "").strip()]
    if not cand_list:
        return False

    # Fast exact match
    cand_set = set(cand_list)
    if t in cand_set:
        return True

    target_aliases = _expand_target_aliases(t)
    # 1. Exact alias hit or boundary match against any candidate skill phrase
    for cs in cand_list:
        if cs in target_aliases:
            return True
        if len(cs) == 1:
            # Never let 1-char skills ("r", "c") match multi-char targets ("React", "Cloud")
            continue
        # Only check cs inside target if cs is at least 2 chars (and skip 'go' inside 'mongodb' via boundary)
        if _contains_term(t, cs):
            return True
        for alias in target_aliases:
            if len(alias) >= 2 and _contains_term(cs, alias):
                return True

    # 2. Meaningful multi-word token overlap (handles elaborated phrases like
    #    "Building Scalable Microservice REST APIs" -> "REST API & Microservices")
    t_tokens = _tokens(t)
    if t_tokens:
        needed = max(2 if len(t_tokens) >= 2 else 1, (len(t_tokens) // 2 + 1) if len(t_tokens) >= 3 else 1)
        for cs in cand_list:
            cs_tokens = _tokens(cs)
            if cs_tokens and len(t_tokens & cs_tokens) >= needed:
                return True

    return False
