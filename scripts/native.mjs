// Медия Контрол — нагласява нативните проекти след `npx cap add android|ios` (пуска се в GitHub Actions).
// node scripts/native.mjs android|ios
// 1) копира native/<платформа>/** върху проекта (икони, splash, TV банер);
// 2) Android: Android TV (leanback, банер, без задължителен тъч), версия и подписване от променливи на средата;
// 3) iOS: обяснения за камера/снимки, без криптиране за износ, езици.
import fs from 'node:fs';
import path from 'node:path';

const root = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..');
const which = process.argv[2];
if (!['android', 'ios'].includes(which)) { console.error('usage: node scripts/native.mjs android|ios'); process.exit(2); }

function copyTree(src, dst) {
  if (!fs.existsSync(src)) return 0;
  let n = 0;
  for (const e of fs.readdirSync(src, {withFileTypes: true})) {
    const s = path.join(src, e.name), d = path.join(dst, e.name);
    if (e.isDirectory()) n += copyTree(s, d);
    else { fs.mkdirSync(path.dirname(d), {recursive: true}); fs.copyFileSync(s, d); n++; }
  }
  return n;
}
function edit(file, fn) {
  const p = path.join(root, file);
  const before = fs.readFileSync(p, 'utf8');
  const after = fn(before);
  if (after !== before) fs.writeFileSync(p, after);
  console.log((after !== before ? 'patched ' : 'same    ') + file);
}
function must(cond, what) { if (!cond) { console.error('native.mjs: не намерих ' + what); process.exit(1); } }

console.log('overlay: ' + copyTree(path.join(root, 'native', which), path.join(root, which)) + ' files');

if (which === 'android') {
  edit('android/app/src/main/AndroidManifest.xml', s => {
    if (!s.includes('android.software.leanback')) {
      must(/<application/.test(s), '<application');
      s = s.replace(/(\s*)<application/, '$1<uses-feature android:name="android.software.leanback" android:required="false" />' +
        '$1<uses-feature android:name="android.hardware.touchscreen" android:required="false" />$1<application');
    }
    if (!s.includes('android:banner=')) s = s.replace(/<application\b/, '<application\n        android:banner="@drawable/banner"');
    if (!s.includes('com.android.vending.BILLING')) s = s.replace(/(\s*)<\/manifest>/, '$1    <uses-permission android:name="com.android.vending.BILLING" />$1</manifest>');
    if (!s.includes('LEANBACK_LAUNCHER')) {
      must(s.includes('android.intent.category.LAUNCHER'), 'LAUNCHER category');
      s = s.replace(/(\s*)<category android:name="android\.intent\.category\.LAUNCHER"\s*\/>/,
        '$1<category android:name="android.intent.category.LAUNCHER" />$1<category android:name="android.intent.category.LEANBACK_LAUNCHER" />');
    }
    return s;
  });
  edit('android/app/build.gradle', s => {
    s = s.replace(/versionCode \d+/, 'versionCode ((System.getenv("VERSION_CODE") ?: "1") as Integer)');
    s = s.replace(/versionName "[^"]*"/, 'versionName (System.getenv("VERSION_NAME") ?: "1.0.0")');
    if (!s.includes('MC_KEYSTORE')) {
      must(/\n    buildTypes \{/.test(s), 'buildTypes {');
      s = s.replace(/\n    buildTypes \{/, `
    signingConfigs {
        release {
            if (System.getenv("MC_KEYSTORE")) {
                storeFile file(System.getenv("MC_KEYSTORE"))
                storePassword System.getenv("MC_KEYSTORE_PASSWORD")
                keyAlias (System.getenv("MC_KEY_ALIAS") ?: "upload")
                keyPassword System.getenv("MC_KEYSTORE_PASSWORD")
            }
        }
    }
    buildTypes {`);
      must(/buildTypes \{\s*release \{/.test(s), 'buildTypes.release');
      s = s.replace(/buildTypes \{(\s*)release \{/, 'buildTypes {$1release {$1    if (System.getenv("MC_KEYSTORE")) { signingConfig signingConfigs.release }');
    }
    return s;
  });
}

if (which === 'ios') {
  edit('ios/App/App/Info.plist', s => {
    const add = {
      CFBundleDisplayName: '<string>Медия Груп</string>', // като името в App Store (Guideline 2.3.8)
      ITSAppUsesNonExemptEncryption: '<false/>',
      NSCameraUsageDescription: '<string>Камерата се ползва само когато снимаш снимка или видео, за да го качиш за екраните.</string>',
      NSPhotoLibraryUsageDescription: '<string>Достъп до снимките, за да избереш файл, който да се показва на екраните.</string>',
      NSPhotoLibraryAddUsageDescription: '<string>За да запазиш изображения и отчети от панела в снимките си.</string>',
      NSMicrophoneUsageDescription: '<string>Микрофонът се ползва само когато записваш видео за екраните.</string>',
      CFBundleLocalizations: '<array><string>bg</string><string>en</string></array>',
      CFBundleDevelopmentRegion: '<string>bg</string>',
      UIViewControllerBasedStatusBarAppearance: '<true/>',
    };
    for (const [k, v] of Object.entries(add)) {
      const re = new RegExp('<key>' + k + '</key>\\s*(<string>[^<]*</string>|<true/>|<false/>|<array>[\\s\\S]*?</array>)');
      if (re.test(s)) s = s.replace(re, '<key>' + k + '</key>\n\t' + v);
      else s = s.replace(/<\/dict>\s*<\/plist>\s*$/, '\t<key>' + k + '</key>\n\t' + v + '\n</dict>\n</plist>\n');
    }
    must(s.includes('NSCameraUsageDescription'), 'Info.plist </dict>');
    return s;
  });
  // Privacy manifest (native/ios/App/App/PrivacyInfo.xcprivacy): @capacitor/preferences и @capacitor/filesystem ползват
  // API, за които Apple иска обявена причина. Файлът влиза в приложението само ако е в „Resources“ на Xcode проекта.
  must(fs.existsSync(path.join(root, 'ios/App/App/PrivacyInfo.xcprivacy')), 'PrivacyInfo.xcprivacy');
  edit('ios/App/App.xcodeproj/project.pbxproj', s => {
    if (s.includes('PrivacyInfo.xcprivacy')) return s;
    const REF = '4D43505249564143594D4631', BLD = '4D43505249564143594D4632';
    const put = (re, line, what) => { must(re.test(s), 'project.pbxproj: ' + what); s = s.replace(re, m => m + line); };
    put(/\/\* Begin PBXBuildFile section \*\/\n/, `\t\t${BLD} /* PrivacyInfo.xcprivacy in Resources */ = {isa = PBXBuildFile; fileRef = ${REF} /* PrivacyInfo.xcprivacy */; };\n`, 'PBXBuildFile');
    put(/\/\* Begin PBXFileReference section \*\/\n/, `\t\t${REF} /* PrivacyInfo.xcprivacy */ = {isa = PBXFileReference; lastKnownFileType = text.xml; path = PrivacyInfo.xcprivacy; sourceTree = "<group>"; };\n`, 'PBXFileReference');
    put(/\/\* App \*\/ = \{\s*isa = PBXGroup;\s*children = \(\n/, `\t\t\t\t${REF} /* PrivacyInfo.xcprivacy */,\n`, 'група App');
    put(/isa = PBXResourcesBuildPhase;\s*buildActionMask = \d+;\s*files = \(\n/, `\t\t\t\t${BLD} /* PrivacyInfo.xcprivacy in Resources */,\n`, 'Resources');
    return s;
  });
}
console.log('native.mjs ' + which + ': готово');
