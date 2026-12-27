#!/bin/bash

SERVER_SUFFIX=${SERVER_SUFFIX:-""}
SERVER_NAMES=${SERVERS:-"ol-home0 ol-covers1 ol-www1"}
SERVERS=$(echo $SERVER_NAMES | sed "s/ /$SERVER_SUFFIX /g")$SERVER_SUFFIX

REPO_DIRS="/opt/olsystem"

for REPO_DIR in $REPO_DIRS; do
    echo $REPO_DIR

    for SERVER in $SERVERS; do
        echo -ne $(printf "%-10s" $(echo $SERVER | cut -f1 -d '.'))"\t"
        ssh $SERVER "cd $REPO_DIR; sudo git rev-parse HEAD"
    done
    echo "---"
done

for SERVER in $SERVERS; do
    echo -ne $(printf "%-10s" $(echo $SERVER | cut -f1 -d '.'))"\t"
    ssh $SERVER 'docker image ls | grep olbase | grep latest'
done
