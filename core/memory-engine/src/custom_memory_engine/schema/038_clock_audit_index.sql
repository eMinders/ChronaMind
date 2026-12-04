-- A-014: both allocator reads select one tenant's clock receipts before evaluating the watermark or transaction ID.
CREATE INDEX audit_event_clock_user_idx ON audit_event USING btree (user_id)
  WHERE event_type = 'clock_allocated';
