#!/bin/sh
# An SSH server for one user and one key. It listens only on the network that compose.yaml creates.
set -eu
mkdir -p "$HOME/.ssh" /tmp/sshd
chmod 700 "$HOME/.ssh" /tmp/sshd
env > "$HOME/.ssh/environment" # commands get the image's PATH and settings
[ -f /tmp/sshd/key ] || ssh-keygen -q -t ed25519 -N '' -f /tmp/sshd/key
exec /usr/sbin/sshd -D -e -f /dev/null -p 2222 -h /tmp/sshd/key \
  -o PidFile=none -o StrictModes=no -o PermitUserEnvironment=yes -o MaxStartups=100 \
  -o AuthorizedKeysFile=/sandbox-key/authorized_keys -o LogLevel=ERROR \
  -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no
