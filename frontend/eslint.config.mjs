import ts from "typescript-eslint";
import vue from "eslint-plugin-vue";
import parser from "vue-eslint-parser";

export default [
  {
    files: ["**/*.ts", "**/*.vue"],
    languageOptions: { parser: ts.parser },
    plugins: { "@typescript-eslint": ts.plugin },
    rules: {
      "@typescript-eslint/no-explicit-any": "error",
      "@typescript-eslint/ban-ts-comment": "error",
      "no-restricted-properties": [
        "error",
        { property: "innerHTML", message: "使用经过审查的安全渲染组件" },
      ],
    },
  },
  {
    files: ["src/**/*.ts", "src/**/*.vue"],
    ignores: ["src/api/client.ts"],
    rules: {
      "no-restricted-globals": [
        "error",
        { name: "fetch", message: "统一使用 api/client" },
      ],
      "no-restricted-syntax": [
        "error",
        {
          selector: "MemberExpression[property.name='fetch']",
          message: "统一使用 api/client",
        },
      ],
    },
  },
  {
    files: ["**/*.vue"],
    languageOptions: { parser, parserOptions: { parser: ts.parser } },
    plugins: { vue },
    rules: {
      "vue/no-v-html": "error",
      "vue/valid-v-for": "error",
      "vue/require-v-for-key": "error",
      "vue/no-mutating-props": "error",
    },
  },
];
