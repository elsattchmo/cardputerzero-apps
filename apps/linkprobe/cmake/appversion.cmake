# One version per app: "version" in the app's app-builder.json (build-deb.sh reads the same file).
# include() before project(); sets APP_VER.
file(READ ${CMAKE_CURRENT_SOURCE_DIR}/app-builder.json _ab)
if(NOT _ab MATCHES "\"version\": *\"([0-9]+\.[0-9]+\.[0-9]+)\"")
    message(FATAL_ERROR "no x.y.z \"version\" in app-builder.json")
endif()
set(APP_VER ${CMAKE_MATCH_1})
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${CMAKE_CURRENT_SOURCE_DIR}/app-builder.json)
