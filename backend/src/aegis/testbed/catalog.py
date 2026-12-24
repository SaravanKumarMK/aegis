"""The two testbeds, their services and how each service is built.

This is configuration, not discovery: the breaker may only pick from services
marked ``breakable`` here, and the reasons for every exclusion are written
down next to the service so they show up in review.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from aegis.contracts.testbed import ServiceInfo, TestbedInfo


class Build(StrEnum):
    NONE = "none"  # datastore image, never rebuilt
    COMPOSE = "compose"  # the base compose file builds it from live source
    DOCKERFILE = "dockerfile"  # upstream Dockerfile in the context, via an override
    OVERLAY = "overlay"  # interpreted: prebuilt image with live source copied over it


class UnitTests(StrEnum):
    NONE = "none"
    GO = "go"  # `go test ./...` inside the builder stage, network off


@dataclass(frozen=True, slots=True)
class ServiceSpec:
    name: str
    language: str
    breakable: bool
    source_dir: str | None = None  # relative to the testbed root
    build: Build = Build.NONE
    context: str | None = None  # build context, defaults to source_dir
    overlay_workdir: str | None = None
    settle_s: float = 6.0  # time after a recreate before a failing probe counts
    tests: UnitTests = UnitTests.NONE
    tests_note: str = "no unit tests shipped"
    # Files that never run in this deployment, so breaking them proves nothing.
    unreachable: tuple[str, ...] = ()
    exclusion_reason: str = ""

    @property
    def build_context(self) -> str | None:
        return self.context or self.source_dir


PROJECT = "aegis-testbed"
# Patch-test copies run inside the same project under prefixed service names.
CANDIDATE_PREFIX = "cand-"


def is_candidate(service: str) -> bool:
    return service.startswith(CANDIDATE_PREFIX)


@dataclass(frozen=True, slots=True)
class TestbedSpec:
    id: str
    name: str
    source_dirname: str  # directory under the sources root
    services: tuple[ServiceSpec, ...]
    app_service: str
    results_service: str | None
    approx_memory_mb: int
    approx_start_s: int
    start_order: tuple[str, ...] = field(default=())

    @property
    def project(self) -> str:
        # Every testbed runs as the one compose project ``aegis-testbed``, so
        # Docker shows Aegis as two groups: ``aegis`` and ``aegis-testbed``.
        # Only one testbed runs at a time, so the name never clashes.
        return PROJECT

    def service(self, name: str) -> ServiceSpec | None:
        return next((s for s in self.services if s.name == name), None)

    @property
    def breakable(self) -> list[ServiceSpec]:
        return [s for s in self.services if s.breakable]

    def service_for_path(self, rel: str) -> ServiceSpec | None:
        """The service whose source directory contains ``rel`` (longest match)."""
        best: ServiceSpec | None = None
        for s in self.services:
            inside = s.source_dir and (rel == s.source_dir or rel.startswith(s.source_dir + "/"))
            if inside and (best is None or len(s.source_dir or "") > len(best.source_dir or "")):
                best = s
        return best

    def info(self) -> TestbedInfo:
        return TestbedInfo(
            id=self.id,
            name=self.name,
            services=[
                ServiceInfo(name=s.name, language=s.language, breakable=s.breakable)
                for s in self.services
            ],
            approx_memory_mb=self.approx_memory_mb,
            approx_start_s=self.approx_start_s,
        )


_EMAIL_EXCLUDED = (
    "checkoutservice logs and swallows a failed confirmation email by design, so the "
    "order still completes and no user journey can observe a broken emailservice"
)

VOTING = TestbedSpec(
    id="voting",
    name="Voting app",
    source_dirname="voting-app",
    app_service="vote",
    results_service="result",
    # Measured, see testbeds/MEASUREMENTS.md (start is warm; cold builds take ~220 s).
    approx_memory_mb=200,
    approx_start_s=30,
    start_order=("redis", "db", "vote", "result", "worker"),
    services=(
        ServiceSpec("vote", "python", True, "vote", Build.COMPOSE, settle_s=5),
        ServiceSpec(
            "result", "javascript", True, "result", Build.COMPOSE, settle_s=6,
            tests_note="shipped tests need a headless browser and network; not run",
        ),
        ServiceSpec("worker", "csharp", True, "worker", Build.COMPOSE, settle_s=8),
        ServiceSpec("redis", "datastore", False, exclusion_reason="datastore image"),
        ServiceSpec("db", "datastore", False, exclusion_reason="datastore image"),
    ),
)

BOUTIQUE = TestbedSpec(
    id="boutique",
    name="Online Boutique",
    source_dirname="online-boutique",
    app_service="frontend",
    results_service=None,
    approx_memory_mb=300,
    approx_start_s=50,
    start_order=(
        "redis-cart", "productcatalogservice", "currencyservice", "cartservice",
        "shippingservice", "paymentservice", "emailservice", "recommendationservice",
        "adservice", "checkoutservice", "frontend",
    ),
    services=(
        ServiceSpec(
            "frontend", "go", True, "src/frontend", Build.DOCKERFILE, settle_s=5,
            tests=UnitTests.GO, tests_note="",
            unreachable=("packaging_info.go", "deployment_details.go"),
        ),
        ServiceSpec("productcatalogservice", "go", True, "src/productcatalogservice",
                    Build.DOCKERFILE, settle_s=5, tests=UnitTests.GO, tests_note=""),
        ServiceSpec("shippingservice", "go", True, "src/shippingservice", Build.DOCKERFILE,
                    settle_s=5, tests=UnitTests.GO, tests_note=""),
        ServiceSpec("checkoutservice", "go", True, "src/checkoutservice", Build.DOCKERFILE,
                    settle_s=5, tests=UnitTests.GO, tests_note=""),
        ServiceSpec("currencyservice", "javascript", True, "src/currencyservice",
                    Build.OVERLAY, overlay_workdir="/usr/src/app", settle_s=6),
        ServiceSpec("paymentservice", "javascript", True, "src/paymentservice",
                    Build.OVERLAY, overlay_workdir="/usr/src/app", settle_s=6),
        ServiceSpec("emailservice", "python", False, "src/emailservice",
                    Build.OVERLAY, overlay_workdir="/email_server",
                    exclusion_reason=_EMAIL_EXCLUDED),
        ServiceSpec("recommendationservice", "python", True, "src/recommendationservice",
                    Build.OVERLAY, overlay_workdir="/recommendationservice", settle_s=8),
        ServiceSpec("adservice", "java", True, "src/adservice", Build.DOCKERFILE,
                    settle_s=25),
        ServiceSpec(
            "cartservice", "csharp", True, "src/cartservice", Build.DOCKERFILE,
            context="src/cartservice/src", settle_s=8,
            tests_note="shipped xunit tests need a NuGet restore (network); not run",
            # Only the Redis store is wired in this deployment.
            unreachable=("SpannerCartStore.cs", "AlloyDBCartStore.cs"),
        ),
        ServiceSpec("redis-cart", "datastore", False, exclusion_reason="datastore image"),
    ),
)

TESTBEDS: dict[str, TestbedSpec] = {t.id: t for t in (VOTING, BOUTIQUE)}


def get(testbed_id: str) -> TestbedSpec | None:
    return TESTBEDS.get(testbed_id)
