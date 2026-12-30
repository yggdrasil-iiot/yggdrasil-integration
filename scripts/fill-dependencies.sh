#!/usr/bin/env bash
# Fetches every third-party file that the builds of the locked repositories need, one build after the other, or shows that
# none is missing.
#
#   bash scripts/fill-dependencies.sh            # fetch, then take our own products out of the local Maven repository again
#   bash scripts/fill-dependencies.sh offline    # run the builds of the gates without the network
#
# Our products are never kept: a gate has to build them from their locked commits. Maven and Gradle both leave
# maven-metadata-local.xml beside what they install, which a fetched file does not have.
set -euo pipefail
cd "$(dirname "$0")/.."
REPOSITORY="${MAVEN_REPOSITORY:-$HOME/.m2/repository}"
maven() { echo "[deps] $1: mvn ${*:2}"; (cd "work/src/$1" && mvn -q -B -ntp ${MAVEN_REPOSITORY:+"-Dmaven.repo.local=$MAVEN_REPOSITORY"} "${@:2}"); }
gradle() { echo "[deps] $1: gradlew ${*:2}"; (cd "work/src/$1" && ./gradlew -q --no-daemon ${MAVEN_REPOSITORY:+"-Dmaven.repo.local=$MAVEN_REPOSITORY"} "${@:2}"); }

bash scripts/checkout-locked.sh bifrost forseti hermod huginn mimir muninn resequence-twin-lab sparkplug-governance-lab
if [ "${1:-}" = offline ]; then
  maven bifrost -o -pl core,sim,gates,heimdall package -DskipTests
  maven muninn -o package -DskipTests
  maven muninn -o -f confirm/pom.xml package -DskipTests
  maven forseti -o install -DskipTests
  maven huginn -o install -DskipTests
  maven mimir -o package -DskipTests
  maven resequence-twin-lab -o -f control/pom.xml package -DskipTests
  maven sparkplug-governance-lab -o install -DskipTests
  gradle hermod --offline :app:installDist :authoring-api:installDist :opcua:installDist :core:publishToMavenLocal :sdk:publishToMavenLocal
  gradle hermod/examples/greet-plugin --offline build
  exit 0
fi
# A test that no module has makes Surefire fetch the library it runs tests with, and runs nothing.
none=(-Dtest=NoSuchTest -Dsurefire.failIfNoSpecifiedTests=false)
maven bifrost install "${none[@]}"
maven muninn install "${none[@]}"
maven muninn -f confirm/pom.xml install "${none[@]}"
maven forseti install "${none[@]}"
maven huginn install "${none[@]}"
maven mimir install "${none[@]}"
maven resequence-twin-lab -f control/pom.xml install "${none[@]}"
maven sparkplug-governance-lab install "${none[@]}"
gradle hermod installDist testClasses :core:publishToMavenLocal :sdk:publishToMavenLocal
gradle hermod/examples/greet-plugin build
find "$REPOSITORY" -name maven-metadata-local.xml -printf '%h\n' | sort | while read -r product; do
  echo "[deps] not kept: ${product#"$REPOSITORY/"}"
  rm -rf "$product"
done
du -sh "$REPOSITORY" "${GRADLE_USER_HOME:-$HOME/.gradle}" 2>/dev/null || true
