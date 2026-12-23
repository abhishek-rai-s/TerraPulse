import { HYBRID_DEM_METHOD as METHOD } from "../lib/dem-source";
import { Cite } from "./Cite";

type BasisId = (typeof METHOD.basis)[number]["id"];

/** The hybrid DEM methodology, shared by the terrain panel and report Annex B. `Heading` sets the heading level;
 *  `linked` turns the citations into links (the dashboard), while the report cites as plain text with an annex list. */
export function HybridDemMethod({ Heading = "h5", className, linked = false }:
  { Heading?: "h4" | "h5" | "h6"; className?: string; linked?: boolean }) {
  // Narrative form: "Grohman et al. (2006)", with the year linked to the work in the dashboard
  const narrative = (id: BasisId) => {
    const [authors, year] = METHOD.basis.find(item => item.id === id)!.cite.split(", ");
    return <>{authors} (<Cite id={id} linked={linked} label={year} />)</>;
  };
  return (
    <section className={["hybrid-dem-method", className].filter(Boolean).join(" ")} aria-label={METHOD.title}>
      <Heading>{METHOD.title.charAt(0).toUpperCase() + METHOD.title.slice(1)}</Heading>
      <p><b>Objective.</b> {METHOD.objective}</p>
      <p><b>Methodological basis.</b></p>
      <ul>
        {METHOD.basis.map(item => <li key={item.id}><b>{narrative(item.id)} – {item.label}:</b> {item.text}</li>)}
      </ul>
      <p><b>TerraPulse implementation.</b></p>
      <ol>
        {METHOD.steps.map(step => <li key={step}>{step}</li>)}
      </ol>
      <p><b>Output.</b> {METHOD.output}</p>
      <p className="hybrid-dem-method-note"><i>Note: TerraPulse uses a modified Delta Surface Fill approach inspired
        by {narrative("grohman2006")}, with distance-aware interpolation conceptually informed
        by {narrative("tao2024")}. It does not reproduce either paper's method exactly.</i></p>
    </section>
  );
}
