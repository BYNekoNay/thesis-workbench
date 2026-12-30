import { locatorLabel } from "@/lib/workspace/display";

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
  const label = locatorLabel(locator);
  if (!LOCATABLE_PATTERN.test(locator) || onLocate === undefined) {
    return (
      <span
        title={`${locator} · 该位置无法在预览中定位（可能是节属性、页眉页脚或参考文献区）`}
        className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-500"
      >
        {label}
      </span>
    );
  }
  return (
    <button
      type="button"
      onClick={() => onLocate(locator)}
      title={`${locator} · 点击在右侧预览中定位`}
      className="rounded bg-sky-50 px-1.5 py-0.5 text-[11px] text-sky-700 hover:bg-sky-100"
    >
      {label}
    </button>
  );
}
