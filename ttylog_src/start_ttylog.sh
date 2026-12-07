#!/bin/bash
#
#
# Copyright (C) 2018 University of Southern California.
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License,
# version 2, as published by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program; if not, write to the Free Software Foundation, Inc.,
# 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301, USA.
#
#

# This program starts the ttylog logger

# Paths come from /etc/acsle/acsle.conf; the defaults below apply if it is missing
if [ -r /etc/acsle/acsle.conf ]; then
    . /etc/acsle/acsle.conf
fi
: ${ACSLE_LIBDIR:=$(dirname "$(readlink -f "$0")")}
: ${TRACE_DIR:=/var/log/ttylog}
: ${CSV_DIR:=/var/log/analyze_cont}
: ${ANNOTATOR_DIR:=/var/log/annotator}
: ${MILESTONE_DIR:=/var/log/milestones}
: ${BLACKLIST_FILE:=/etc/acsle/blacklist.conf}

# `acsle sync` on the XDC reads the logs with acsle-export. Run it directly so
# each sync isn't recorded as a session (which would copy the logs into new
# traces). acsle-export only reads the two log directories and the blacklist,
# so this lets nothing else run unrecorded. Words are split without globbing.
case "$SSH_ORIGINAL_COMMAND" in
    acsle-export|"acsle-export "*)
        set -f
        set -- $SSH_ORIGINAL_COMMAND
        shift
        exec acsle-export "$@"
        ;;
esac

user_groups=$(groups)
exit_flag=1

if command -v sudo > /dev/null 2>&1; then
    sudo="sudo"
else 
    sudo=""
    exit_flag=0 # No sudo group means everyones in the sudo group
fi

for group in $user_groups
do
    if [ "$group" = "root" ] || [ "$group" = "$sudo" ] || [ "$group" = "wheel" ]
    then
        exit_flag=0
        break
    else
        continue
    fi
done

if [ $exit_flag = 1 ]
then
    exec bash
    exit
fi


function clean_up {
        echo
        $sudo bash -c "echo 'END tty_sid:$CNT' >> $LOGPATH"
        # Stop ttylog and its strace (one process group, from setsid). Under
        # ForceCommand the connection closes anyway, but after acsle-record it
        # stays open and would keep tracing the shell you return to.
        PSTRING_KILL=$(ps -o args -p ${PID_TTYLOG} --no-headers 2>/dev/null)
        if [[ $PSTRING_KILL =~ ttylog\ ${TTY} ]]; then
            $sudo kill -- -${PID_TTYLOG} 2>/dev/null
        fi
        for i in $(seq 1 50); do
            PSTRING_KILL=$(ps -o args -p ${PID_CONTCSV} --no-headers 2>/dev/null)
            [[ $PSTRING_KILL =~ ${CONTCSVPATH} ]] || break
            sleep 0.1
        done
        if [[ $PSTRING_KILL =~ ${CONTCSVPATH} ]]; then
            $sudo kill ${PID_CONTCSV} 2>/dev/null
        fi
        # ttylog is stopped by now, so this isn't recorded in the trace
        echo "acsle: session $CNT saved"
        show_paths
        PSTRING_KILL=$(ps -o args -p ${PID_ANNOTATOR} --no-headers 2>/dev/null)
        if [[ $PSTRING_KILL =~ ${ANNOTATORPATH} ]]; then
            $sudo kill ${PID_ANNOTATOR} 2>/dev/null
        fi
        PSTRING_KILL=$(ps -o args -p ${PID_INTERVENTION} --no-headers 2>/dev/null)
        if [[ $PSTRING_KILL =~ ${ANNOTATORPATH} ]]; then
            $sudo kill ${PID_INTERVENTION} 2>/dev/null
        fi
        exit
    }

function show_paths {
    echo "acsle:   trace: $LOGPATH"
    echo "acsle:   csv:   $CONTCSVPATH"
}

function start_up {
    
    TTY_CMD=$(tty)
    TTY=${TTY_CMD:5}

    HN=$(cat /proc/sys/kernel/hostname)
    USER=$(whoami)

    $sudo mkdir -p $TRACE_DIR/
    #Checking for the existence for a log file constructed using hostname, project name, and experiment name
    #A log file constructed using just the hostname will also work fine.
    COUNTFILE=$TRACE_DIR/count.$USER
    if $sudo [ -e "$COUNTFILE" ]; then
        CNT=$($sudo cat $COUNTFILE)
        let CNT++
    else
        CNT=0
    fi
    while $sudo [ -e "$TRACE_DIR/ttylog.$HN.$USER.$CNT.trace" ]; do
        let CNT++
    done
    echo $CNT | $sudo tee $COUNTFILE > /dev/null

    export TTY_SID=$CNT
    export TTY_USER=$USER
    LOGPATH=$TRACE_DIR/ttylog.$HN.$USER.$CNT.trace

    $sudo touch $LOGPATH
    $sudo chmod ugo+rw $LOGPATH
    ERRPATH=$TRACE_DIR/ttylog.$HN.$USER.$CNT.err
    $sudo touch $ERRPATH
    $sudo chmod ugo+rw $ERRPATH

    
    # IDs for the XDC database. count.<user> starts over at 0 after a reimage,
    # so the session UUID is what tells sessions apart. node-id lives as long
    # as the logs on this disk do; a reimage wipes it and a new one is made.
    NODEID_FILE=$TRACE_DIR/node-id
    if ! $sudo [ -s "$NODEID_FILE" ]; then
        cat /proc/sys/kernel/random/uuid | $sudo tee "$NODEID_FILE" > /dev/null
        $sudo chmod 644 "$NODEID_FILE"
    fi
    NODE_ID=$($sudo head -n 1 "$NODEID_FILE")
    SESSION_UUID=$(cat /proc/sys/kernel/random/uuid)
    BOOT_ID=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)
    export ACSLE_SESSION_UUID=$SESSION_UUID

    # analyze_continuous.py reads the header up to the "Home directory" line,
    # so new header lines go before it
    echo "starting session w tty_sid:$CNT" >> $LOGPATH
    echo "User prompt is ${USER}@${HN%%.*}" >> $LOGPATH
    echo "Session UUID is ${SESSION_UUID}" >> $LOGPATH
    echo "Node ID is ${NODE_ID}" >> $LOGPATH
    echo "Boot ID is ${BOOT_ID}" >> $LOGPATH
    echo "Home directory is ${HOME}" >> $LOGPATH

   }
   

if [ -z "$SSH_ORIGINAL_COMMAND" ]; then

    #Kill background processes
    trap clean_up exit

    start_up

    # Annotator requires existence of a CSV file produced by analyze_continuous.py
    # Create a directory for storing CSV's from analyze_continuous.py
    # This directory is wiped off when the experiment is swapped off
    CONTCSVDIR="$CSV_DIR/"
    if ! $sudo [ -d $CONTCSVDIR ]; then
        $sudo mkdir -p $CONTCSVDIR
    fi
    CONTCSVPATH=${CONTCSVDIR}analyze.$USER.$CNT.csv

    # Printed before ttylog attaches, so it isn't recorded in the trace
    echo "acsle: recording session $CNT"
    show_paths

    setsid $sudo $ACSLE_LIBDIR/ttylog $TTY >> $LOGPATH 2>> $ERRPATH < /dev/null &
    PID_TTYLOG=$!

    setsid $sudo python3 $ACSLE_LIBDIR/analyze_continuous.py ${LOGPATH} ${CONTCSVPATH} "${BLACKLIST_FILE}" 2>/dev/null < /dev/null &
    PID_CONTCSV=$!

    # Create an empty CSV file if no such file exists.
    if ! $sudo [ -f $CONTCSVPATH ]; then
        $sudo touch ${CONTCSVPATH}
    fi

    # Create a directory to for storing output from annotator script
    # This directory is wiped off when the experiment is swapped off
    ANNDIR="$ANNOTATOR_DIR/"
    if ! $sudo [ -d $ANNDIR ]; then
        $sudo mkdir -p $ANNDIR
    fi
    ANNOTATORPATH=${ANNDIR}annotate.$USER.$CNT
    # This file contains the milestones file
    MILESTONEFILE="$MILESTONE_DIR/milestone_file"
    MILESTONEMESS="$MILESTONE_DIR/milestone_messages"
    if $sudo [ -f $MILESTONEFILE ]; then
        if ! $sudo [ -f ${ANNOTATORPATH} ]; then
            $sudo touch ${ANNOTATORPATH}
        fi
        $sudo perl $ACSLE_LIBDIR/milestones-lbl.pl ${MILESTONEFILE} ${CONTCSVPATH} ${ANNOTATORPATH} 2>/dev/null &
        PID_ANNOTATOR=$!
        $sudo python3 $ACSLE_LIBDIR/intervention.py ${ANNOTATORPATH} ${MILESTONEFILE} ${MILESTONEMESS} 2>/dev/null &
        PID_INTERVENTION=$!
    fi

    bash

elif [ "$(echo ${SSH_ORIGINAL_COMMAND} | grep '^sftp' )" ]; then

    # sftp-server lives in a different place on each distro
    for SFTP_SERVER in /usr/lib/openssh/sftp-server /usr/libexec/openssh/sftp-server \
                       /usr/lib/ssh/sftp-server /usr/libexec/sftp-server /usr/lib/misc/sftp-server; do
        [ -x "$SFTP_SERVER" ] && exec "$SFTP_SERVER"
    done
    echo "sftp-server not found" >&2
    exit 1

elif [ "$(echo ${SSH_ORIGINAL_COMMAND} | grep '^scp' )" ]; then

    start_up

    time=`date +%s`

    echo "${SSH_ORIGINAL_COMMAND};$time" >> $LOGPATH
    
    printf "<file copy dialogue>\nEND tty_sid:$CNT\n;$time" >> $LOGPATH
    
    exec ${SSH_ORIGINAL_COMMAND}

elif [ "$(echo ${SSH_ORIGINAL_COMMAND})" ]; then

    start_up

    time=`date +%s`

    echo  "${SSH_ORIGINAL_COMMAND};$time" >> $LOGPATH

    TMPPATH=/tmp/sshcmds.$RANDOM.sh
    $(echo $SSH_ORIGINAL_COMMAND >> $TMPPATH)
    bash $TMPPATH 2>&1 | tee -a $LOGPATH
    printf "END tty_sid:$CNT\n;$time" >> $LOGPATH
    rm -f $TMPPATH

fi
