#!/usr/bin/env python3
"""Fill the isolated Android build cache from the public Gradle repositories."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import package_app
import p4a_distribution


GRADLE_SHA256 = 'ed1a8d686605fd7c23bdf62c7fc7add1c5b23b2bbc3721e661934ef4a4911d7c'
WRAPPER_FILES = ('gradlew', 'gradle/wrapper/gradle-wrapper.jar', 'gradle/wrapper/gradle-wrapper.properties')
GOOGLE_AUTH = package_app.GOOGLE_PLAY_AUTH

BUILD = '''buildscript {
    repositories { google(); mavenCentral() }
    dependencies { classpath 'com.android.tools.build:gradle:8.11.0' }
}
repositories { google(); mavenCentral() }
apply plugin: 'com.android.application'
android {
    namespace 'org.myai.buildverification'
    compileSdkVersion 35
    buildToolsVersion '35.0.0'
    defaultConfig {
        minSdkVersion 26
        targetSdkVersion 35
        versionCode 1
        versionName '0.1'
    }
}
'''
MANIFEST = (
    '<manifest xmlns:android="http://schemas.android.com/apk/res/android">'
    '<application android:label="Build fixture"/></manifest>\n'
)


def prepare(arch, *, release=False, google_auth=False):
    package_app.load_build_support()
    core, product = package_app.core, package_app.product
    cache = core.HOST / 'host-python/gradle'
    dist = core._native_for(arch) / 'p4a/dists' / product.DIST
    for path in (dist, cache, core.SDK):
        core.provision._no_symlink_parents(path)
        if not path.is_dir():
            raise ValueError('Android build directory is missing: ' + str(path))
    package_app.clean_generated_sdk_metadata()
    core._verified_inputs()

    with TemporaryDirectory(prefix='myai-gradle-preparation-', dir=core.CORE) as folder:
        project = Path(folder)
        for filename in WRAPPER_FILES:
            source = dist / filename
            core.provision._no_symlink_parents(source)
            if not source.is_file() or p4a_distribution._sha(source) != p4a_distribution.KNOWN[filename]:
                raise ValueError('Unexpected Gradle wrapper file: ' + filename)
            destination = project / filename
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)

        properties = project / WRAPPER_FILES[-1]
        with properties.open('a', encoding='utf-8') as output:
            output.write('\ndistributionSha256Sum=' + GRADLE_SHA256 + '\n')
        (project / 'settings.gradle').write_text("rootProject.name = 'myai-gradle-preflight'\n", encoding='utf-8')
        build = BUILD
        if google_auth:
            build += (
                f"\ndependencies {{ implementation '{GOOGLE_AUTH}'; implementation '{package_app.KOTLIN_STDLIB}' }}\n"
            )
            (project / 'gradle.properties').write_text('android.useAndroidX=true\n', encoding='utf-8')
        (project / 'build.gradle').write_text(build, encoding='utf-8')
        (project / 'src/main').mkdir(parents=True)
        (project / 'src/main/AndroidManifest.xml').write_text(MANIFEST, encoding='utf-8')
        (project / 'java-home').mkdir()
        (project / 'android-user').mkdir()
        env = {
            'PATH': '/usr/bin:/bin',
            'LANG': 'C.UTF-8',
            'GRADLE_USER_HOME': str(cache),
            'ANDROID_HOME': str(core.SDK),
            'ANDROID_SDK_ROOT': str(core.SDK),
            'ANDROID_USER_HOME': str(project / 'android-user'),
            'ANDROID_SDK_DISABLE_AUTO_DOWNLOAD': 'true',
            'JAVA_TOOL_OPTIONS': '-Duser.home=' + str(project / 'java-home'),
        }
        try:
            tasks = ('assembleRelease', 'lintRelease') if release else ('assembleDebug',)
            subprocess.run(
                [str(project / 'gradlew'), '--no-daemon', '--max-workers=2', *tasks],
                cwd=project,
                env=env,
                check=True,
                timeout=300,
            )
        finally:
            package_app.clean_generated_sdk_metadata()
        variant = 'release' if release else 'debug'
        suffix = '-unsigned' if release else ''
        if not (project / f'build/outputs/apk/{variant}/myai-gradle-preflight-{variant}{suffix}.apk').is_file():
            raise ValueError('Gradle did not produce the synthetic APK')
    return {
        'status': 'prepared',
        'gradle_cache': str(cache),
        'gradle_sha256': GRADLE_SHA256,
        'release': release,
        'google_auth': GOOGLE_AUTH if google_auth else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--arch', choices=('x86_64', 'arm64-v8a'), default='x86_64')
    parser.add_argument('--prepare', action='store_true', help='download dependencies with the pinned wrapper')
    parser.add_argument('--release', action='store_true', help='prepare release lint dependencies')
    parser.add_argument(
        '--google-auth', action='store_true', help='prepare the optional Google Android authorization libraries'
    )
    args = parser.parse_args()
    if args.prepare:
        print(json.dumps(prepare(args.arch, release=args.release, google_auth=args.google_auth)))
    else:
        print(
            json.dumps(
                {
                    'status': 'plan',
                    'gradle': '8.14.3',
                    'android_plugin': '8.11.0',
                    'arch': args.arch,
                    'release': args.release,
                    'google_auth': GOOGLE_AUTH if args.google_auth else None,
                }
            )
        )


if __name__ == '__main__':
    main()
