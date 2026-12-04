function value = bds_capture_read_json(path)
%BDS_CAPTURE_READ_JSON Read UTF-8 mailbox and request files on every platform.
file = fopen(path,'rb');
assert(file >= 0,'Cannot open analysis mailbox file.');
cleanup = onCleanup(@() fclose(file));
bytes = fread(file,Inf,'*uint8').';
value = jsondecode(native2unicode(bytes,'UTF-8'));
end
