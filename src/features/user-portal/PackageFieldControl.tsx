import { ServiceJsonField, type ServiceJsonFieldShape } from "../../components/ServiceJsonField";
import UserMediaInput, { type UserMediaKind } from "../../components/UserMediaInput";
import type { ActivePackageField } from "./types";

interface PackageFieldControlProps {
  field: ActivePackageField;
  value: unknown;
  userId: string;
  busy: boolean;
  readOnly?: boolean;
  uploadingKey: string;
  uploadProgress?: { completed: number; total: number };
  onChange: (value: unknown) => void;
  onUpload: (files: File[]) => void;
}

export function PackageFieldControl({
  field,
  value,
  userId,
  busy,
  readOnly,
  uploadingKey,
  uploadProgress,
  onChange,
  onUpload,
}: PackageFieldControlProps) {
  const isReadOnly = Boolean(readOnly);
  const isMedia = /image|video|audio/.test(field.type);
  const isMultipleMedia = /\[\]|_list|images|videos|audios/.test(field.type);
  return (
    <label className="zclient-field" data-field-key={field.key} data-field-type={field.type}>
      {!isMedia && <span className="zclient-field-label">{field.label}</span>}
      {isMedia ? <UserMediaInput
        label={field.label}
        kind={(/audio/.test(field.type) ? "audio" : /video/.test(field.type) ? "video" : "image") as UserMediaKind}
        multiple={isMultipleMedia}
        value={value}
        userId={userId}
        disabled={busy}
        uploading={uploadingKey === field.key}
        uploadProgress={uploadingKey === field.key ? uploadProgress : undefined}
        onUpload={onUpload}
        onMove={(index, offset) => {
          const items = Array.isArray(value) ? [...value] : value === undefined || value === null || value === "" ? [] : [value];
          const target = index + offset;
          if (index < 0 || index >= items.length || target < 0 || target >= items.length) return;
          [items[index], items[target]] = [items[target], items[index]];
          onChange(items);
        }}
        onRemove={index => {
          const items = Array.isArray(value) ? value : value === undefined || value === null || value === "" ? [] : [value];
          onChange(isMultipleMedia ? items.filter((_item, position) => position !== index) : "");
        }}
        onClear={() => onChange("")}
      />
      : field.type === "select" ? <select className="zclient-input" value={String(value ?? "")} onChange={event => onChange(event.target.value)}>
        <option value="">请选择</option>{field.options?.map(option => <option key={option}>{option}</option>)}
      </select> : field.type === "boolean" ? <input type="checkbox" disabled={busy || isReadOnly} checked={(value ?? field.defaultValue) === true} onChange={event => onChange(event.target.checked)} />
        : field.type === "number" ? <input className="zclient-input" type="number" step="any" value={value === undefined ? "" : String(value)} onChange={event => onChange(event.target.value)} />
          : field.type === "textarea" || field.type === "json"
            ? <ServiceJsonField
                field={field as unknown as ServiceJsonFieldShape}
                value={value}
                disabled={busy}
                onChange={onChange}
              />
            : <input className="zclient-input" type="text" readOnly={isReadOnly} disabled={busy || isReadOnly} placeholder={String((field as { placeholder?: string }).placeholder ?? "")} value={typeof value === "string" ? value : value === undefined ? "" : String(value)} onChange={event => onChange(event.target.value)} />}
    </label>
  );
}
