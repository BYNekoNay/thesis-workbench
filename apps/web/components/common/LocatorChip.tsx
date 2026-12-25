/** locator 全集（封闭）：8 种，来自 docx_engine/parser 与 relations。 */
export const LOCATOR_PATTERN =
  /^docx:(?:body\/(?:p\[\d+\](?:\/(?:figure|equation)\[\d+\])?|tbl\[\d+\])|section\[\d+\]|header\[\d+\]|footer\[\d+\]|references)$/;

/** 预览里可能有落点的子集：节属性/页眉页脚/参考文献无法定位。 */
export const LOCATABLE_PATTERN =
  /^docx:body\/(?:p\[\d+\](?:\/(?:figure|equation)\[\d+\])?|tbl\[\d+\])$/;

export function LocatorChip({
  locator,
  onLocate,
}: {
  locator: string;
  onLocate?: (locator: string) => void;
}) {
  if (!LOCATABLE_PATTERN.test(locator) || onLocate === undefined) {
    return (
      <code
        title="该位置无法在预览中定位（可能是节属性、页眉页脚或参考文献区）"
        className="rounded bg-slate-100 px-1 py-0.5 font-mono text-[12px] text-slate-400"
      >
        {locator}
      </code>
    );
  }
  return (
    <button
      type="button"
      onClick={() => onLocate(locator)}
      title="点击在预览中定位"
      className="rounded bg-sky-50 px-1 py-0.5 font-mono text-[12px] text-sky-700 underline decoration-dotted hover:bg-sky-100"
    >
      {locator}
    </button>
  );
}
