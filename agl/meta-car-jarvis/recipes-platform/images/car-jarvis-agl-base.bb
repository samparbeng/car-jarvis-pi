# AGL's Flutter IVI demo (home screen, KUKSA vehicle data, PipeWire audio) plus
# the system packages Car Jarvis uses. agl/customize-image.sh adds Car Jarvis.
require recipes-platform/images/agl-ivi-demo-flutter.bb

SUMMARY = "AGL IVI demo (Flutter) with the base packages for Car Jarvis"

IMAGE_INSTALL:append = " packagegroup-car-jarvis-base"

# ptest stays in DISTRO_FEATURES (so AGL's prebuilt sstate matches), but the
# test suites themselves aren't needed on the card.
EXTRA_IMAGE_FEATURES:remove = "ptest-pkgs"
IMAGE_INSTALL:remove = "lua-ptest xmlsec1-ptest libxml2-ptest"
