#!/bin/bash
# Stops the hourly agent and removes it from launchd. Your data in MongoDB stays.
LABEL="com.jobsearchhelper.agent"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null && echo "Stopped." || echo "It wasn't running."
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
echo "Removed."
