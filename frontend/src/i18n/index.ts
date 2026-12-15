import i18n, { type BackendModule } from "i18next";
import { initReactI18next } from "react-i18next";
import en from "../locales/en/translation.json" with { type: "json" };
import {
  ENABLED_LOCALES,
  LANGUAGE_STORAGE_KEY,
  LOCALE_LABELS,
  SUPPORTED_LOCALES,
  getBrowserLanguages,
  persistLanguage,
  readStoredLanguage,
  resolveInitialLanguage,
  setDocumentLanguage,
  type SupportedLocale,
} from "./language.ts";

export {
  ENABLED_LOCALES,
  LANGUAGE_STORAGE_KEY,
  LOCALE_LABELS,
  SUPPORTED_LOCALES,
  type SupportedLocale,
} from "./language.ts";

// English is the synchronous fallback. The explicit map gives Vite one
// independently cached chunk per other language and keeps imports bounded.
const catalogs = {
  "de": () => import("../locales/de/translation.json", { with: { type: "json" } }),
  "fr": () => import("../locales/fr/translation.json", { with: { type: "json" } }),
  "es": () => import("../locales/es/translation.json", { with: { type: "json" } }),
  "it": () => import("../locales/it/translation.json", { with: { type: "json" } }),
  "pt-BR": () => import("../locales/pt-BR/translation.json", { with: { type: "json" } }),
  "zh-CN": () => import("../locales/zh-CN/translation.json", { with: { type: "json" } }),
  "ja": () => import("../locales/ja/translation.json", { with: { type: "json" } }),
  "ko": () => import("../locales/ko/translation.json", { with: { type: "json" } }),
  "nl": () => import("../locales/nl/translation.json", { with: { type: "json" } }),
  "ru": () => import("../locales/ru/translation.json", { with: { type: "json" } }),
  "pl": () => import("../locales/pl/translation.json", { with: { type: "json" } }),
  "tr": () => import("../locales/tr/translation.json", { with: { type: "json" } }),
  "ca": () => import("../locales/ca/translation.json", { with: { type: "json" } }),
} satisfies Record<Exclude<SupportedLocale, "en">, () => Promise<unknown>>;

const localeBackend: BackendModule = {
  type: "backend",
  init() {},
  read(language, _namespace, callback) {
    if (language === "en") return callback(null, en);
    if (!Object.prototype.hasOwnProperty.call(catalogs, language)) return callback(null, {});
    const load = catalogs[language as keyof typeof catalogs];
    void load().then(
      (module) => callback(null, module.default),
      (error) => callback(error, false),
    );
  },
};

export const initialLanguage = resolveInitialLanguage({
  saved: readStoredLanguage(),
  browserLanguages: getBrowserLanguages(),
  enabled: ENABLED_LOCALES,
});

export const languageReady = i18n.use(localeBackend).use(initReactI18next).init({
  resources: { en: { translation: en } },
  partialBundledLanguages: true,
  load: "currentOnly",
  lng: initialLanguage,
  fallbackLng: "en",
  supportedLngs: [...SUPPORTED_LOCALES],
  interpolation: { escapeValue: false },
  returnEmptyString: false,
  initAsync: false,
  react: { useSuspense: false },
});

setDocumentLanguage(initialLanguage);
i18n.on("languageChanged", (language) => {
  setDocumentLanguage(language);
});

export function changeLanguage(language: SupportedLocale): Promise<unknown> {
  if (!ENABLED_LOCALES.includes(language)) return Promise.resolve(i18n.t);
  persistLanguage(language);
  return i18n.changeLanguage(language);
}

export default i18n;
