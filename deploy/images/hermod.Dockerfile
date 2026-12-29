# Hermod's worker, its control plane and its command line, built from the commit that stack-lock.json names. scripts/cluster.sh
# puts the libraries of each into app/ and authoring-api/. A manifest says which of them runs.
FROM eclipse-temurin:21-jre@sha256:29a28010cbba870b62ada5c495c258393aef8476c9ba886059de4901024bbd6b
COPY app/ /hermod/app/
COPY authoring-api/ /hermod/authoring-api/
USER 10001:10001
WORKDIR /tmp
ENTRYPOINT ["java", "-XX:MaxRAMPercentage=60"]
