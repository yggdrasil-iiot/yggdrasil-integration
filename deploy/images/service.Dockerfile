# A service that is a jar, built from the commit that stack-lock.json names. scripts/cluster.sh puts the jar into app/.
# Nothing of a site is in here: the release, the keys and the addresses are mounted or set where it runs.
FROM eclipse-temurin:21-jre@sha256:29a28010cbba870b62ada5c495c258393aef8476c9ba886059de4901024bbd6b
COPY app/ logback.xml /app/
USER 10001:10001
WORKDIR /tmp
ENTRYPOINT ["java", "-XX:MaxRAMPercentage=60", "-Dlogback.configurationFile=/app/logback.xml", "-jar", "/app/app.jar"]
