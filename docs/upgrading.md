A 0.3.0 directory store is converted with `precis pcb convert-designs` before 0.4.0 reads it. The old documents are left in the source. Undo history starts at the conversion.

To migrate the host's catalogue footprints, export its `part_footprints` table
as JSON lines with the columns `lcsc`, `pads`, `pin_map`, `courtyard`,
`centroid`, `holes`, `graphics`, `raw`, `escape`, `kicad_mod`, `model_3d`,
`source` and `fetched_at`. Use JSON values for jsonb and ISO 8601 timestamps
with a zone. Run `precis pcb load-footprints --from FILE --to DEST` to write
the rows under `pcb-catalog/footprints/` in the destination directory store.
The command reports each row, continues after refusals and exits nonzero
if any row failed. The source file is preserved.
