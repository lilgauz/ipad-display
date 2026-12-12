"""Writes the small JSON files the apps check for updates.

  host  <installer.exe> <build> <version> <commit> <out.json>
        latest.json for the desktop app's updater (build number, SHA-256, URL)
  ipa   <IPadDisplay.ipa> <build> <version> <out.json>
        a SideStore/AltStore source listing the iPad app, so SideStore shows updates
"""
import datetime
import hashlib
import json
import os
import sys

REPO = os.environ.get("GITHUB_REPOSITORY", "lilgauz/ipad-display")
NOW = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def host(exe, build, version, commit, out):
    data = open(exe, "rb").read()
    m = {"build": int(build), "version": version, "commit": commit, "date": NOW,
         "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
         "url": f"https://github.com/{REPO}/releases/download/host-latest/{os.path.basename(exe)}"}
    json.dump(m, open(out, "w"), indent=2)


def ipa(path, build, version, out):
    raw = f"https://raw.githubusercontent.com/{REPO}/main"
    src = {
        "name": "iPad Display",
        "identifier": "com.ipaddisplay.source",
        "subtitle": "Your own builds of the iPad Display app",
        "iconURL": f"{raw}/ios/IPadDisplay/Assets.xcassets/AppIcon.appiconset/icon-1024.png",
        "apps": [{
            "name": "iPad Display",
            "bundleIdentifier": "com.ipaddisplay.viewer",
            "developerName": "iPad Display",
            "subtitle": "Your iPad as a second screen over USB-C",
            "localizedDescription": "The iPad side of iPad Display: a second screen, button deck "
                                    "and drawing tablet for your PC, over USB-C or Wi-Fi.",
            "iconURL": f"{raw}/ios/IPadDisplay/Assets.xcassets/AppIcon.appiconset/icon-1024.png",
            "tintColor": "4F8CFF",
            "versions": [{
                "version": version, "buildVersion": str(build), "date": NOW,
                "downloadURL": f"https://github.com/{REPO}/releases/download/latest/IPadDisplay.ipa",
                "size": os.path.getsize(path), "minOSVersion": "16.0",
                "localizedDescription": f"Build {build}",
            }],
            "appPermissions": {"entitlements": [], "privacy": {
                "NSLocalNetworkUsageDescription": "iPad Display connects to your PC over Wi-Fi when the "
                                                  "USB-C cable isn't plugged in."}},
        }],
        "news": [],
    }
    json.dump(src, open(out, "w"), indent=2)


if __name__ == "__main__":
    kind, *args = sys.argv[1:]
    {"host": host, "ipa": ipa}[kind](*args)
