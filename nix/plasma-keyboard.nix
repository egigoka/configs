# Builds the egigoka/plasma-keyboard fork (a Qt Virtual Keyboard based on-screen
# keyboard that integrates with Plasma via the input-method-v1 Wayland protocol).
# Not in nixpkgs, and SteamOS's root is read-only, so we package it here and let
# home-manager install it into the user profile. KWin launches it as the input
# method (see kwinrc [Wayland] InputMethod), so the cross-toolkit Wayland protocol
# keeps the nix-built binary working against the system Plasma session.
{ lib
, stdenv
, fetchFromGitHub
, cmake
, ninja
, pkg-config
, gettext
, extra-cmake-modules
, wrapQtAppsHook
, qtbase
, qtdeclarative
, qtmultimedia
, qtsvg
, qtwayland
, wayland
, wayland-protocols
, plasma-wayland-protocols
, libxkbcommon
, libpinyin
, libchewing
, libhangul
, anthy
, kcoreaddons
, ki18n
, kcmutils
, kconfig
, kglobalaccel
, kguiaddons
, kpackage
, kirigami
, libplasma
, kemoji
, mesa
}:

stdenv.mkDerivation (finalAttrs: {
  pname = "plasma-keyboard";
  version = "6.8.80-unstable-c17b054.e15";

  src = fetchFromGitHub {
    owner = "egigoka";
    repo = "plasma-keyboard";
    rev = "c17b0543f1b3ba863e944e8ae5defb984079bea1";
    hash = "sha256-PRHqK9XCRIXl3pFKKF4E/YuGYvWgHK41iqnC9lMCV6Q=";
  };

  nativeBuildInputs = [
    cmake
    ninja
    pkg-config
    gettext
    extra-cmake-modules
    wrapQtAppsHook
    qtwayland # qtwaylandscanner build tool
  ];

  buildInputs = [
    qtbase
    qtdeclarative
    qtmultimedia
    qtsvg
    qtwayland
    wayland
    wayland-protocols
    plasma-wayland-protocols
    libxkbcommon
    libpinyin
    libchewing
    libhangul
    anthy
    kcoreaddons
    ki18n
    kcmutils
    kconfig
    kglobalaccel
    kguiaddons
    kpackage
    kirigami
    libplasma # provides PlasmaQuick
    kemoji
  ];

  cmakeFlags = [ "-DPLASMA_KEYBOARD_BUILD_VERSION=${finalAttrs.version}" ];

  # The PlasmaQuick and KF6 version floors (PROJECT_DEP_VERSION, KF6_MIN_VERSION)
  # are KDE's automated per-release bumps. nixpkgs-26.05 ships KF6 6.26.0 and
  # libplasma 6.6.5, which provide the same APIs this builds against. Drop/lower
  # the pins so it configures cleanly against the available packages.
  postPatch = ''
    substituteInPlace CMakeLists.txt \
      --replace-fail 'set(KF6_MIN_VERSION "6.30.0")' 'set(KF6_MIN_VERSION "6.26.0")' \
      --replace-fail 'find_package(PlasmaQuick ''${PROJECT_DEP_VERSION} REQUIRED)' 'find_package(PlasmaQuick REQUIRED)'
  '';

  # The shipped .desktop has a bare `Exec=plasma-keyboard`; KWin won't have the
  # nix profile on PATH, so point it at the absolute (wrapped) binary path.
  postInstall = ''
    substituteInPlace $out/share/applications/org.kde.plasma.keyboard.desktop \
      --replace-fail 'Exec=plasma-keyboard' "Exec=$out/bin/plasma-keyboard"
    cp $out/share/applications/org.kde.plasma.keyboard.desktop \
      $out/share/applications/org.kde.plasma.keyboard.${finalAttrs.version}.desktop
  '';

  # Point libglvnd at Nix Mesa's absolute-path EGL ICD. SteamOS's ICD JSON uses
  # a relative libEGL_mesa.so.0 that Nix's dynamic linker cannot resolve.
  # Also expose $out/share and kemoji/share on XDG_DATA_DIRS so KWin-launched
  # plasma-keyboard always locates its layout KPackages, diacritics, and emoji dicts.
  qtWrapperArgs = [
    "--set-default"
    "__EGL_VENDOR_LIBRARY_DIRS"
    "${mesa}/share/glvnd/egl_vendor.d"
    "--set-default"
    "__EGL_VENDOR_LIBRARY_FILENAMES"
    "${mesa}/share/glvnd/egl_vendor.d/50_mesa.json"
    "--prefix"
    "XDG_DATA_DIRS"
    ":"
    "${placeholder "out"}/share:${kemoji}/share"
  ];

  meta = {
    description = "Qt Virtual Keyboard based on-screen keyboard for Plasma (egigoka fork)";
    homepage = "https://github.com/egigoka/plasma-keyboard";
    license = with lib.licenses; [ gpl2Only gpl3Only bsd2 lgpl21Only ];
    mainProgram = "plasma-keyboard";
    platforms = lib.platforms.linux;
  };
})
