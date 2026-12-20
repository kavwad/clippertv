-- Gmail now confirms a new forwarding address with a link instead of a code
-- in the subject. Settings shows the link until the first receipt arrives.
ALTER TABLE tap_addresses ADD COLUMN confirm_url TEXT;
