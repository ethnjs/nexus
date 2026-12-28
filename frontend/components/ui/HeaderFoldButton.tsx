import styles from "@/components/ui/HeaderFoldButton.module.css";
import { IconFoldUp, IconUnfoldDown } from "@/components/ui/Icons";

/** Folds the page header into the Topbar, or puts it back. */
export function HeaderFoldButton({ folded, onClick }: { folded: boolean; onClick: () => void }) {
  const label = folded ? "Show page header" : "Hide page header";
  const Icon = folded ? IconUnfoldDown : IconFoldUp;
  return (
    <button
      type="button"
      className={styles.button}
      onClick={onClick}
      title={label}
      aria-label={label}
      aria-expanded={!folded}
    >
      <Icon size={14} />
    </button>
  );
}
