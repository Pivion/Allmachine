#!/bin/sh
# Takes out what may not be passed on, and stops at anything new of that kind.
set -eu
# dpkg and not apt: nothing else may go with them.
dpkg --purge google-chrome-stable rar
rm -rf /opt/google /etc/apt/sources.list.d/google-chrome.* /etc/cron.daily/google-chrome \
    /usr/share/keyrings/google-chrome.gpg
# Google's repository and its key stay: a desktop where somebody chooses Chrome
# gets it from there. The package must not add the repository a second time.
printf 'repo_add_once="false"\nrepo_reenable_on_distupgrade="false"\n' > /etc/default/google-chrome
test -s /etc/apt/sources.list.d/google-linux.sources
test -s /etc/apt/keyrings/google-chrome.asc
test -s /usr/share/selkies/google-chrome.sh
# Firefox takes over by itself, and Chrome again where it is installed later.
test "$(readlink -f /usr/bin/x-www-browser)" = "$(readlink -f /usr/bin/firefox)"

# Reviewed and passed on, with their terms in THIRD-PARTY.md:
#   unrar: may be included in other software free of charge
#   the two Intel video drivers: open, with parts that come without source
#   libnvidia-egl-gbm1, nvtop: open, only of use with a driver that is not
allowed=" unrar i965-va-driver-shaders intel-media-va-driver-non-free libnvidia-egl-gbm1 nvtop "
# Which part of Ubuntu a package is from is said by its index only. It is read
# into a folder of its own, so nothing of it stays in the image.
index=$(mktemp -d)
chmod 755 "$index"
mkdir -p "$index/lists/partial" "$index/cache/archives/partial"
set -- -o "Dir::State::lists=$index/lists" -o "Dir::Cache=$index/cache" -o Dir::Etc::sourceparts=- \
    -o Dir::Etc::sourcelist=/etc/apt/sources.list.d/ubuntu.sources
apt-get "$@" -o Acquire::Retries=3 update --error-on=any > /dev/null
dpkg-query -W -f='${Package}\n' | sort -u | xargs apt-cache "$@" show 2> /dev/null |
    awk '/^Package: /{name=$2} /^Filename: pool\/(multiverse|restricted)\//{print name}' | sort -u > "$index/found"
# Without a known one in it, the index was not read.
grep -qx unrar "$index/found"
while read -r name; do
    case "$allowed" in
        *" $name "*) ;;
        *) echo "$name is not under an open licence. Review it." >&2; exit 1 ;;
    esac
done < "$index/found"
rm -rf "$index"
# From somewhere other than Ubuntu.
dpkg-query -W -f='${Package} ${Origin} ${Maintainer}\n' | grep -viE 'ubuntu|debian|canonical' | while read -r name rest; do
    case "$name" in
        firefox) ;;
        *) echo "$name ($rest) does not come from Ubuntu. Review it." >&2; exit 1 ;;
    esac
done
