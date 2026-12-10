"""Qwen dropdown with a separate edit action on each voice row."""
import tkinter as tk
from tkinter import ttk


class QwenVoicePicker(ttk.Combobox):
    def __init__(self, parent, voice_var, names, create_label, select, edit):
        super().__init__(parent, textvariable=voice_var, state='readonly')
        self.voice_var = voice_var
        self.names = names
        self.create_label = create_label
        self.select = select
        self.edit = edit
        self.popup = None
        for sequence in ('<ButtonPress-1>', '<Down>', '<Return>', '<space>'):
            self.bind(sequence, self._open_from_event)

    def _open_from_event(self, event):
        self.open()
        return 'break'

    def open(self):
        if self.popup is not None:
            self.close()
            return
        popup = self.popup = tk.Toplevel(self)
        popup.withdraw()
        popup.overrideredirect(True)
        popup.transient(self.winfo_toplevel())
        popup.columnconfigure(0, weight=1)
        popup.rowconfigure(0, weight=1)
        names = (*self.names(), self.create_label)
        tree = self.tree = ttk.Treeview(popup, columns=('name', 'edit'), show='', selectmode='browse',
                                        height=min(9, len(names)))
        tree.column('name', width=max(80, self.winfo_width() - 82))
        tree.column('edit', width=60, stretch=False, anchor='center')
        tree.grid(row=0, column=0, sticky='nsew')
        if len(names) > 9:
            scrollbar = ttk.Scrollbar(popup, orient='vertical', command=tree.yview)
            scrollbar.grid(row=0, column=1, sticky='ns')
            tree.configure(yscrollcommand=scrollbar.set)
        for index, name in enumerate(names):
            tree.insert('', 'end', iid=str(index), values=(name, ''))
        current = str(names.index(self.voice_var.get()))
        tree.selection_set(current)
        tree.focus(current)
        tree.see(current)
        shown = ''

        def highlight(row):
            nonlocal shown
            if row == shown:
                return
            if shown:
                tree.set(shown, 'edit', '')
            shown = row
            if row and names[int(row)] != self.create_label:
                tree.set(row, 'edit', '编辑')

        def activate(row, editing=False):
            if not row:
                return 'break'
            name = names[int(row)]
            self.close()
            if editing and name != self.create_label:
                self.edit(name)
            elif not editing:
                self.select(name)
            return 'break'

        def click(event):
            row = tree.identify_row(event.y)
            editing = row and names[int(row)] != self.create_label and tree.identify_column(event.x) == '#2'
            return activate(row, editing)

        def outside(event):
            if not (popup.winfo_rootx() <= event.x_root < popup.winfo_rootx() + popup.winfo_width()
                    and popup.winfo_rooty() <= event.y_root < popup.winfo_rooty() + popup.winfo_height()):
                self.close()

        pointer_job = None
        last_pointer = None

        def track_pointer():
            nonlocal pointer_job, last_pointer
            # macOS can suppress motion events in a borderless popup with a local grab.
            x, y = tree.winfo_pointerxy()
            position = (x - tree.winfo_rootx(), y - tree.winfo_rooty())
            inside = 0 <= position[0] < tree.winfo_width() and 0 <= position[1] < tree.winfo_height()
            target = (position, tree.identify_row(position[1])) if inside else None
            if target != last_pointer:
                last_pointer = target
                highlight(target[1] if target else tree.focus())
            pointer_job = tree.after(30, track_pointer)

        def stop_tracking(event):
            if pointer_job is not None:
                tree.after_cancel(pointer_job)

        tree.bind('<Destroy>', stop_tracking)
        tree.bind('<<TreeviewSelect>>', lambda event: highlight(tree.focus()))
        tree.bind('<ButtonPress-1>', click)
        tree.bind('<Return>', lambda event: activate(tree.focus()))
        tree.bind('<F2>', lambda event: activate(tree.focus(), True))
        popup.bind('<ButtonPress-1>', outside)
        popup.bind('<Escape>', lambda event: self.close())
        popup.bind('<Tab>', lambda event: self.close())
        highlight(current)
        popup.update_idletasks()
        height = popup.winfo_reqheight()
        y = self.winfo_rooty() + self.winfo_height()
        if y + height > self.winfo_screenheight():
            y = self.winfo_rooty() - height
        popup.geometry(f'{max(self.winfo_width(), 160)}x{height}+{self.winfo_rootx()}+{y}')
        popup.deiconify()
        popup.update_idletasks()
        popup.grab_set()
        tree.focus_set()
        track_pointer()

    def close(self):
        if self.popup is not None:
            self.popup.destroy()
            self.popup = None
            self.focus_set()
