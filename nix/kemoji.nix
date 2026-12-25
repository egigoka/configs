# Builds KDE's KEmoji library (required by plasma-keyboard >= 6.8 for its
# built-in emoji picker and search strip). Not yet in nixpkgs-26.05.
{ lib
, stdenv
, fetchFromGitLab
, cmake
, ninja
, gettext
, extra-cmake-modules
, qtbase
, qtdeclarative
, ki18n
, kirigami
}:

stdenv.mkDerivation {
  pname = "kemoji";
  version = "0.1.0-unstable-60ff0d5";

  src = fetchFromGitLab {
    domain = "invent.kde.org";
    owner = "libraries";
    repo = "kemoji";
    rev = "60ff0d592cdf84c386f765581bb4256717ad191a";
    hash = "sha256-wmpMMN3uBM95YhdnJzf6uZM8XH7IKqw5BhbrEDbx28M=";
  };

  nativeBuildInputs = [
    cmake
    ninja
    gettext
    extra-cmake-modules
  ];

  buildInputs = [
    qtbase
    qtdeclarative
    ki18n
    kirigami
  ];

  dontWrapQtApps = true;

  cmakeFlags = [
    "-DBUILD_TESTING=OFF"
  ];

  meta = {
    description = "KDE emoji data and QML picker library";
    homepage = "https://invent.kde.org/libraries/kemoji";
    license = with lib.licenses; [ lgpl21Only lgpl3Only bsd2 ];
    platforms = lib.platforms.linux;
  };
}
