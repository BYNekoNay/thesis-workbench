export function FileField({
  label,
  accept,
  file,
  onPick,
}: {
  label: string;
  accept: string;
  file: File | null;
  onPick: (file: File | null) => void;
}) {
  return (
    <div>
      <p className="mb-1 text-[11px] text-slate-500">{label}</p>
      <label className="inline-flex max-w-full cursor-pointer items-center gap-2 rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-700 hover:border-slate-400">
        <input
          type="file"
          accept={accept}
          className="hidden"
          onChange={(event) => onPick(event.target.files?.[0] ?? null)}
        />
        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-medium">选择文件</span>
        <span className="max-w-[160px] truncate">{file ? file.name : "未选择"}</span>
      </label>
    </div>
  );
}
