"""The release values of the one list of add-ons MyAI knows. Only an edit of this file sets them: no profile,
environment variable or request can. With both empty MyAI offers nothing."""

# https address of the signed list (``tools/packages/build_list.py``).
LIST_URL = 'https://raw.githubusercontent.com/Lars-Koenig-Git/MyAI-Erweiterungen/main/offers.myai'
# The Ed25519 public key (32 bytes) that signs the list and every package it names.
PUBLIC_KEY = bytes.fromhex('2523a498291fa81dd0f8e870ff9e1ba2c16edc8f1adfe6619cdf6cbe50fd9498')
