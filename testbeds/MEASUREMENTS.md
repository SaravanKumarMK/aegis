# Testbed measurements

Measured on 2026-12-24 on the development laptop: Windows 11, Docker Desktop
29.10.1, 7.47 GiB given to the Docker VM, 18 CPUs. Other, unrelated Compose
projects were running at the same time (about 2.4 GiB), which is the realistic
case for this machine. Every number comes from a real run through the testbed
agent's signed API (`backend/tests/docker/test_testbed_agent_docker.py` and
manual runs with the same agent image). Memory is the sum of `docker stats
--no-stream` usage over the testbed's containers, taken about 10 s after the
first journey probe passed.

## Steady state

| Testbed | Containers | Memory (sum) | Largest containers |
|---|---|---|---|
| Voting app | 5 | **199 MiB** | vote 69, db 68, worker 30, result 23, redis 9 MiB |
| Online Boutique v0.10.8 | 11 | **291 MiB** | adservice 83, recommendation 38, email 40, cart 39, currency 32 MiB |

The testbed agent itself uses about 57 MiB. A patch test runs a second,
isolated copy of the whole testbed for its duration (about the same memory
again) plus the build.

## Startup time (start job: pull, build, start, healthy, first journey probe)

| Testbed | Measured | Conditions |
|---|---|---|
| Voting app | **223 s** | cold: builds vote, result and the .NET worker; base images already pulled |
| Online Boutique | **49 s** | release images already pulled (a fresh machine pulls them first) |

Not yet measured: a warm voting start (image cache hot) and a boutique start
with nothing pulled. The automated suite that records both was blocked when
the Docker daemon stopped answering under unrelated load; rerun
`pytest tests/docker -m docker -s` and add its printed JSON here.

## Break, patch and recovery times

| Operation | Voting app | Online Boutique |
|---|---|---|
| Verified break (mutation path) | 47 s, 2 attempts | 175 s, 2 attempts (a Python service); one earlier run gave up after 6 attempts in 22 min, before operator weighting |
| Patch test (candidate stack on an internal network) | 26 s | 106 s (Python overlay build); 695 s for a Go service on a cold cache (golang image pull, module download, `go test`, candidate) |
| Patch apply (rebuild, recreate, journey probe) | 14 s | 79 s |
| Reset (down, restore source, clear vault) | 6 s | 38 s |

## Notes

* Compiled services (Go, Java, C#) dominate break time on Online Boutique: each
  rejected attempt is a full image build. The first build of each language
  also pulls its SDK image (golang, temurin JDK, .NET SDK), which is cached
  afterwards.
* A break is only accepted when the journey probe fails three times in a row
  after the service settles, so a slow-starting JVM cannot be mistaken for a
  fault.
