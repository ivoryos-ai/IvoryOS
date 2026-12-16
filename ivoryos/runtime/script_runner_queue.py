import threading
import uuid

from ivoryos.models import WorkflowRun, db
from ivoryos.parsers.serialize import sanitize_for_json
from ivoryos.runtime import task_conditions
from ivoryos.runtime.live_config import describe as describe_change
from ivoryos.runtime.run_events import TABLE_EDITED, event as run_event
from ivoryos.runtime.runner_runtime import ensure_deck
from ivoryos.runtime.state import global_state


class ScriptRunnerQueueMixin:
    # events of the run in progress (see ivoryos.runtime.run_events); None between runs
    run_events = None
    # database id of the run in progress, which its events are saved to
    run_id = None
    # events arrive from requests and from the runner; one save at a time, so a
    # slow save cannot write an older list over a newer one
    _events_lock = threading.Lock()

    def record_event(self, kind, detail=None, **data):
        """Note something that happened to the run in progress, such as the user
        pausing or stopping it, and save it with the run straight away, so it is
        kept even if the run never gets to finish. Does nothing between runs."""
        events = self.run_events
        if events is None:
            return
        with self._events_lock:
            events.append(run_event(kind, detail, **data))
            self._save_run_events(list(events))

    def _save_run_events(self, events):
        if self.run_id is None or self.current_app is None:
            return
        try:
            # an app context of its own gives the save its own session, so it neither
            # commits nor discards anything the runner has in progress
            with self.current_app.app_context():
                run = db.session.get(WorkflowRun, self.run_id)
                if run is not None:
                    run.events = sanitize_for_json(events)
                    db.session.commit()
        except Exception as e:
            if self.logger:
                self.logger.error(f"Could not save the run's events: {e}")

    def handle_input_submission(self, value):
        """Resume execution with user input"""
        if self.waiting_for_input:
            self.input_value = value
            self.pause_event.set()
            return True
        return False

    def toggle_pause(self):
        """Toggles between pausing and resuming the script"""
        if self.paused or self.queue_paused:
            self.paused = False
            self.queue_paused = False
            self.pause_event.set()  # Resume the script
            if self.logger:
                self.logger.info('Resume script')
            if self.socketio:
                self.socketio.emit('pause_status', {'paused': False})
            self._process_queue()
            return "Resumed"
        else:
            self.paused = True
            self.queue_paused = True
            if self.logger:
                self.logger.info('Pause script')
            self.pause_event.clear()  # Pause the script
            if self.socketio:
                self.socketio.emit('pause_status', {'paused': True})
            return "Paused"

    def pause_status(self):
        """Toggles between pausing and resuming the script"""
        return self.paused or self.queue_paused

    def reset_stop_event(self):
        """Resets the stop event"""
        self.stop_pending_event.clear()
        self.stop_current_event.clear()
        self.stop_cleanup_event.clear()
        self.pause_event.set()

    def get_queue_status(self):
        """Returns the current queue status"""
        queue_status = []
        for i, task in enumerate(self.execution_queue):
            # Basic info
            info = {
                "id": i,
                "uid": task.get("uid"),
                "name": task.get("run_name", "untitled"),
                "status": "pending",
                "args": f"{task.get('repeat_count', 1)} iteration(s)" if not task.get('config') else f"Config: {len(task.get('config'))} entries",
                "submitted_by": task.get("submitted_by"),
            }
            
            # Add detailed info for the modal
            details = {}
            if task.get("submitted_by"):
                details["Submitted By"] = task.get("submitted_by")
            if task.get("repeat_count"):
                details["Mode"] = "Repeated Execution"
                details["Repeat Count"] = task.get("repeat_count")
            
            if task.get("config"):
                details["Mode"] = "Configuration List"
                config_data = task.get("config")
                details["Config Entries"] = len(config_data)
                # Show a preview of the first 5 entries to avoid sending too much data
                details["Config Preview (First 5)"] = config_data[:5]
                # If it's a list of dicts, maybe show the first one or just say it's a list
                # For CSV loaded configs, it is a list of dicts
            
            if task.get("batch_size"):
                details["Batch Size"] = task.get("batch_size")
                
            if task.get("history"):
                 details["History File"] = task.get("history")

            # Optimization details
            if task.get("optimizer_cls"):
                details["Mode"] = "Bayesian Optimization"
                details["Optimizer"] = task.get("optimizer_cls").__name__
                
            if task.get("objectives"):
                details["Objectives"] = task.get("objectives")
                
            if task.get("parameters"):
                details["Parameters"] = task.get("parameters")
                
            if task.get("constraints"):
                details["Constraints"] = task.get("constraints")
                
            if task.get("additional_params"):
                details["Additional Params"] = task.get("additional_params")

            info["details"] = details
            
            # Use display_name if available for the main "name" field
            if task.get("display_name"):
                 info["name"] = task.get("display_name")
                 details["Run Name"] = task.get("run_name") # Keep internal name in details
                 
            queue_status.append(info)

        return queue_status

    def reserved_run_names(self):
        """Run names already claimed by the running task and the queued ones.

        A run is only recorded in the database once it starts, so a name picked
        for a new task has to avoid these as well as the names of past runs.
        """
        tasks = list(self.execution_queue)
        if self.current_task:
            tasks.append(self.current_task)
        return {task["run_name"] for task in tasks if task.get("run_name")}

    def _queued_task(self, uid):
        return next((task for task in self.execution_queue if task.get("uid") == uid), None)

    def get_task_conditions(self, uid):
        """The editable run conditions of a queued task, or ``None`` once it left the queue."""
        task = self._queued_task(uid)
        return None if task is None else task_conditions.editable_conditions(task)

    def update_task_conditions(self, uid, changes, unique_name=None):
        """Apply an edited name and run conditions to a queued task.

        ``unique_name`` is passed on to :func:`task_conditions.parse_changes`.
        Returns ``False`` when the task has already started or was removed, and
        raises ``ValueError`` with a message for the user when a value is unusable.
        """
        task = self._queued_task(uid)
        if task is None:
            return False
        updates = task_conditions.parse_changes(task, changes, unique_name=unique_name)
        if self._queued_task(uid) is not task:
            # it started while the changes were being checked
            return False
        task.update(updates)
        if self.logger:
            self.logger.info(f"Updated run conditions of queued task: {task.get('run_name')}")
        self._emit_queue_status()
        return True

    def _running_config(self, uid=None):
        """The running task and its live config table, if it runs a config table."""
        live, task = self.live_config, self.current_task
        if live is None or task is None or (uid is not None and task.get("uid") != uid):
            return None, None
        return task, live

    def get_running_config(self):
        """The config table of the running task with each row's status, or ``None``
        when no config run is in progress."""
        task, live = self._running_config()
        if live is None:
            return None
        return {"uid": task.get("uid"), "name": task.get("run_name"),
                "batch_size": task.get("batch_size") or 1, **live.view()}

    def edit_running_config(self, uid, rows):
        """Apply an edited table to the rows of the running task that have not finished.

        Returns notes about changes the run had already moved past, or ``None``
        when task ``uid`` is not the one running. Raises ``ValueError`` with a
        message for the user when a value cannot run; then nothing changes.
        """
        task, live = self._running_config(uid)
        if live is None:
            return None
        changes, notes = live.edit(rows)
        if changes:
            self.record_event(TABLE_EDITED, "\n".join(describe_change(change) for change in changes), changes=changes)
            # rows added or removed move the total on every page's progress bar
            self._emit_progress()
        if self.logger:
            for change in changes:
                self.logger.info(f"Config table edited: {describe_change(change)}")
            for note in notes:
                self.logger.warning(note)
        return notes

    def get_current_task_details(self):
        """Returns the full details for the currently executing task"""
        try:
            if self.current_task:
                task = self.current_task
                details = {}
                if task.get("submitted_by"):
                    details["Submitted By"] = task.get("submitted_by")
                if task.get("repeat_count"):
                    details["Mode"] = "Repeated Execution"
                    details["Repeat Count"] = task.get("repeat_count")

                if task.get("config"):
                    details["Mode"] = "Configuration List"
                    details["Config Entries"] = len(task.get("config"))
                    details["Full Config"] = task.get("config")

                if task.get("batch_size"):
                    details["Batch Size"] = task.get("batch_size")

                if task.get("history"):
                    details["History File"] = task.get("history")

                # Optimization details
                if task.get("optimizer_cls"):
                    details["Mode"] = "Bayesian Optimization"
                    details["Optimizer"] = task.get("optimizer_cls").__name__

                if task.get("objectives"):
                    details["Objectives"] = task.get("objectives")

                if task.get("parameters"):
                    details["Parameters"] = task.get("parameters")

                if task.get("constraints"):
                    details["Constraints"] = task.get("constraints")

                if task.get("additional_params"):
                    details["Additional Params"] = task.get("additional_params")

                return details
        except Exception as e:
            if self.logger:
                self.logger.error(f"Error getting current task details: {e}")
        return None

    def get_task_details(self, task_index):
        """Returns the full details for a specific task"""
        try:
            task_index = int(task_index)
            if 0 <= task_index < len(self.execution_queue):
                task = self.execution_queue[task_index]
                details = {}
                details["Task Name"] = task.get("display_name") or task.get("run_name", "untitled")
                if task.get("repeat_count"):
                    details["Mode"] = "Repeated Execution"
                    details["Repeat Count"] = task.get("repeat_count")
                
                if task.get("config"):
                    details["Mode"] = "Configuration List"
                    details["Config Entries"] = len(task.get("config"))
                    # Return full config here
                    details["Full Config"] = task.get("config")
                
                if task.get("batch_size"):
                    details["Batch Size"] = task.get("batch_size")
                    
                if task.get("history"):
                     details["History File"] = task.get("history")

                # Optimization details
                if task.get("optimizer_cls"):
                    details["Mode"] = "Bayesian Optimization"
                    details["Optimizer"] = task.get("optimizer_cls").__name__
                    
                if task.get("objectives"):
                    details["Objectives"] = task.get("objectives")
                    
                if task.get("parameters"):
                    details["Parameters"] = task.get("parameters")
                    
                if task.get("constraints"):
                    details["Constraints"] = task.get("constraints")
                    
                if task.get("additional_params"):
                    details["Additional Params"] = task.get("additional_params")
                    
                return details
        except Exception as e:
            if self.logger:
                self.logger.error(f"Error getting task details: {e}")
        return None

    def update_task_name(self, task_index, new_name):
        """Updates the display name of a task in the queue"""
        try:
            task_index = int(task_index)
            if 0 <= task_index < len(self.execution_queue):
                task = self.execution_queue[task_index]
                task["display_name"] = new_name
                if self.logger:
                    self.logger.info(f"Updated task {task_index} name to: {new_name}")
                self._emit_queue_status()
                return True
        except Exception as e:
            if self.logger:
                self.logger.error(f"Error updating task name: {e}")
        return False

    def remove_task(self, task_index):
        """Removes a task from the queue"""
        try:
            task_index = int(task_index)
            if 0 <= task_index < len(self.execution_queue):
                task = self.execution_queue.pop(task_index)
                if self.logger:
                    self.logger.info(f"Removed task from queue: {task.get('run_name')}")
                self._emit_queue_status()
                return True
        except Exception as e:
            if self.logger:
                self.logger.error(f"Error removing task: {e}")
        return False

    def reorder_tasks(self, task_index, direction):
        """Reorder tasks in the queue"""
        try:
            task_index = int(task_index)
            if direction == "up" and task_index > 0:
                self.execution_queue[task_index], self.execution_queue[task_index - 1] = \
                    self.execution_queue[task_index - 1], self.execution_queue[task_index]
                self._emit_queue_status()
                return True
            elif direction == "down" and task_index < len(self.execution_queue) - 1:
                self.execution_queue[task_index], self.execution_queue[task_index + 1] = \
                    self.execution_queue[task_index + 1], self.execution_queue[task_index]
                self._emit_queue_status()
                return True
        except Exception as e:
            if self.logger:
                self.logger.error(f"Error reordering tasks: {e}")
        return False


    def abort_pending(self, continue_queue=True):
        """Abort the pending iteration after the current is finished"""
        self.stop_pending_event.set()
        if self.logger:
            self.logger.info("Abort pending tasks")
            
        has_pending = len(self.execution_queue) > 0
        if not continue_queue and has_pending:
            self.queue_paused = True
            if self.socketio:
                self.socketio.emit('pause_status', {'paused': True})
        else:
            self.queue_paused = False
            # self.paused = False
            # if not self.pause_event.is_set():
            #     self.pause_event.set()
            if self.socketio:
                self.socketio.emit('pause_status', {'paused': False})

    def abort_cleanup(self):
        """Abort the pending iteration after the current is finished"""
        self.stop_cleanup_event.set()
        self.logger.info("Abort cleanup")

    def stop_execution(self, continue_queue=True, cleanup=False):
        """Force stop everything, including ongoing tasks. Cleanup still runs when ``cleanup`` is True."""
        if self.logger:
            self.logger.info("Stop execution")
        self.stop_current_event.set()
        self.abort_pending()
        if not cleanup:
            self.abort_cleanup()
        
        has_pending = len(self.execution_queue) > 0
        
        # unpause the internal state and unblock the thread so it can exit
        self.paused = False
        if not self.pause_event.is_set():
            self.pause_event.set()
            
        if continue_queue or not has_pending:
            self.queue_paused = False

            if self.socketio:
                self.socketio.emit('pause_status', {'paused': False})
        else:
            self.queue_paused = True
            if self.socketio:
                self.socketio.emit('pause_status', {'paused': True})


    def run_script(self, script, repeat_count=1, run_name=None, logger=None, socketio=None, config=None,
                   output_path="", compiled=False, current_app=None, history=None, optimizer=None, batch_mode=None,
                   batch_size=1, objectives=None, parameters=None, constraints=None, steps=None, optimizer_cls=None,
                   additional_params=None, on_start=None, display_name=None, submitted_by=None):
        """Queue a run. ``submitted_by`` is the username of who submitted it, kept with the run
        however long it waits in the queue."""

        self.socketio = socketio
        self.logger = logger
        ensure_deck()

        # print("history", history)
        if self.current_app is None:
            self.current_app = current_app
        # time.sleep(1)  # Optional: may help ensure deck readiness

        
        # Clear residual config for simple repeat runs, but preserve it for 
        # Bayesian optimization which might use both repeat_count and config in the future
        if repeat_count and not optimizer_cls and not optimizer:
            config = None

        task = {
            "script": script,
            "repeat_count": repeat_count,
            "run_name": run_name,
            "config": config,
            "output_path": output_path,
            "current_app": current_app,
            "compiled": compiled,
            "history": history,
            "optimizer": optimizer,
            "batch_mode": batch_mode,
            "batch_size": batch_size,
            "objectives": objectives,
            "parameters": parameters,
            "constraints": constraints,
            "steps": steps,
            "optimizer_cls": optimizer_cls,
            "additional_params": additional_params,
            "on_start": on_start,
            "display_name": display_name,
            "submitted_by": submitted_by,
            # positions shift as the queue advances; this keeps naming the same task
            "uid": uuid.uuid4().hex,
        }
        # handle status when workflow queued during single task execution
        was_busy = self.lock.locked() or self.queue_paused
        self.execution_queue.append(task)
        self._emit_queue_status()
        if self.logger:
            self.logger.info(f"Added task to queue: {run_name}")

        if not was_busy:
            # Start immediately when the runner is idle.
            self.paused = False
            self.queue_paused = False
            self.pause_event.set()
            if self.socketio:
                self.socketio.emit('pause_status', {'paused': False})
            
        return self._process_queue()
        
    def _emit_busy_status(self, to=None):
        """Emit the current execution busy status to frontend (every page, or the session id `to`)"""
        if self.socketio:
            self.socketio.emit('busy_status', {
                'is_running': self.lock.locked(),
                'queue_length': len(self.execution_queue),
                'paused': self.paused or self.queue_paused,
                # the single step running, if one holds the lock (see GlobalState.running_step)
                'task': global_state.running_step,
            }, to=to)

    def _emit_queue_status(self, to=None):
        """Emit the current queue to frontend (every page, or the session id `to`)"""
        if self.socketio:
            self.socketio.emit('queue_status', self.get_queue_status(), to=to)

    def _process_queue(self):
        """Process the next task in the queue if the runner is free"""
        # Try to acquire lock without blocking
        if not self.lock.acquire(blocking=False):
            self._emit_busy_status()
            return "queued"

        if not self.execution_queue:
            self.lock.release()
            return "empty"
            
        if self.paused or self.queue_paused:
            self.lock.release()
            return "paused"
            
        # Get next task
        task = self.execution_queue.pop(0)
        self._emit_queue_status()
        self.current_task = task # Store current task details
        # todo should check if stop event was set and then check with user to make sure
        #  they want to continue with the queue or abort or pause the queue? in case they need to
        #  manually fix something before continuing
        self.reset_stop_event()

        thread = threading.Thread(
            target=self._run_with_stop_check,
            kwargs={key: value for key, value in task.items() if key != "uid"}
        )
        self._emit_busy_status()
        thread.start()
        return thread
